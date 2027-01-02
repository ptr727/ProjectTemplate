#!/usr/bin/env python3
"""Record and verify that a local review pass covered this branch's current content.

`AGENTS.md` and the `local-strict-review` skill hold the rule about when a local review is owed.
This script is what makes that rule checkable rather than a second copy of it. A review pass records
a receipt keyed on the content it reviewed. A capture point asks whether a receipt still covers what
is about to be pushed. Capture points are a git pre-push hook, a skill step, and a session about to
claim done.

The key is over the content of the changed paths, plus the merge-base commit that fixes what
"changed" means. It is deliberately not over the diff text. Which paths count is read from three
sides, the commit at HEAD, the real index, and the staged working tree. Each path's recorded
state is read from the last two alone. That split is what lets a review run before the commit while
the check runs at the push. Reviewing untracked work and then committing it unchanged leaves the key
identical. Changing one byte moves it.

Every identity in the key is computed by git rather than reconstructed here. That is the point worth
stating plainly, because reconstructing one is where this went wrong twice. A blob id hashed from
the working tree's raw bytes does not equal the id git stores whenever a filter sits between them.
This repository's own `.gitattributes` applies one to every text file, so `git add` moved the key on
any CRLF file. A file mode derived from `stat` disagrees with git's on any checkout where
`core.fileMode` is off. So the working tree's own state is read by staging it into a throwaway index
that git builds. The result is compared against the real index that git already maintains. Both
sides then carry git's own answer, filters, modes, renames, deletions, symlinks, and submodules
included.

Each path contributes the set of distinct states it is in, the throwaway index's and the real
one's. When they agree the set collapses to one member, which is what makes `git add` and
`git commit` invisible to the key. They diverge when content is staged that the working
tree no longer holds, or when a mode changed. The set then has more than one member, and the key
moves. Reading the real index rather than the working tree alone is what stops content being
staged that the key never saw.

That invisibility is a property of an untracked file rather than of `git add` in general. Staging a
**modified tracked** file collapses a state that named the index separately. That is because the
index held the base content and now holds the working tree's. So the key moves although no content
changed. The consequence for a caller is an ordering one. Record a pass over what is already
committed, and staging can no longer move the key underneath it.

HEAD is read for membership only, and never for a path's state. Without it, content already
committed and then undone in the tree leaves the changed set entirely. That is because the index,
the working tree, and the merge base then all agree the path is absent or unchanged. Yet the commit
a push delivers still carries it. `git rm` a file the branch added is the shortest way there, and
where it was the only changed path the whole set empties. Keeping HEAD out of the state is what
leaves the ordinary commit invisible. A path already in the set through its index and working-tree
state keeps the same recorded state once HEAD holds that state too.

What the key covers is the net content this branch introduces against its target, not the series
of commits that produced it. The difference is worth stating plainly because two consequences
follow. An interactive rebase or an amend that leaves the tree byte-identical, changing only commit
messages or authorship, keeps the same key. So does a branch that adds a file in one commit and
deletes it in a later one. The commits carry content, the net result carries none, and the key
follows the net result.

That is the intended scope rather than a gap. A feature branch reaches `develop` as a squash and
`develop` reaches `main` as a merge. So the net diff is what actually lands, and it is what a
reviewer reads. Commit messages are governed by `git-commit-conventions` rather than by a content
review. But a capture point built on this must not be described as covering the commit series.
A reviewer who needs to see intermediate churn has to read the range itself.

Three known cases move the key though nothing that would be pushed changed, all erring toward
demanding another review rather than skipping one. An intent-to-add entry (`git add -N`, which some
tooling issues implicitly) sits in the real index as the empty blob. The throwaway index holds the
real content. A new untracked file that `.gitignore` does not cover enters the changed set. That is
because a file not yet added is exactly what a review has to read. And staging a modified tracked
file moves the key for the reason the paragraph above gives.

What this key does not do is tie the content it describes to the commit a push delivers. A push-time
caller has to add that for itself. The key reads the index and the working tree, and a push carries
HEAD. So the two describe the same content only while the working tree agrees with HEAD. Where they
disagree, HEAD can hold content the tree has since replaced, which a pass over the tree never read.
Membership puts that path in the digest and stops there. A pass recorded in that state is recorded
over that same digest and covers it, so `check` answers covered and nothing here refuses. Closing it
is the caller's own test, not a better message from this one. `.husky/pre-push` compares the working
tree against HEAD and refuses the push itself. A capture point that skips that test has no
protection against this whatever `check` says.

This script holds no review logic. It drives backends. `agent-skill` is the `local-strict-review`
subagent pass, which only a live agent session can run, so the engine records it rather than
invoking it. `coderabbit-cli` is headless and is the one backend a git hook can execute by itself.

A recorded pass means a review ran over exactly this content. It never means the content is clean.
Disposing of what a review found is judgment, per `pr-review-conduct`'s outcomes, so a pass is
recorded whether the pass raised findings or none.

An `agent-skill` pass is recorded from the report its reviewer wrote, never from a count the caller
types. A typed count binds the record to nothing the reviewer produced. So a driver that misread or
imagined a review could record one that never reported. The report opens with the digest it was
written for, and each later non-blank line is one finding. `record` refuses a report that is absent
or names another digest. It stores the report's sha256 and derives the count from its lines.

A pass split across reviewers has one report per part. `status --parts` names them, and each name
says which part it is, of how many, and of which split. So `record` reads the part count from the
names rather than from its caller. It refuses a set with a part missing or from another split.

Usage: python3 scripts/local_review.py status [--target '<branch>'] [--parts '<count>']
           the content digest, which backends hold a pass on it, and its reportPath. With --parts
           it names a new split's reportPaths instead, one per part.
       python3 scripts/local_review.py record --reviewer '<id>' --expect-digest '<digest>'
                                             --report '<path>' [--target '<branch>']
           record that <id> reviewed the content `status` reported as <digest>. The count comes
           from the report at <path>. A split pass repeats --report, once per part. It refuses when
           the content has moved, a report does not match, or a part is missing.
       python3 scripts/local_review.py check [--target '<branch>']
           exit 0 covered, 1 not covered, 2 could not run. A branch holding no net content
           against its target is covered, there being nothing for a review to read.
       python3 scripts/local_review.py run --backend coderabbit-cli [--target '<branch>']
           execute a headless backend and record its pass.

Exit codes are three-valued on purpose, per AGENTS.md "Report an execution boundary separately
from a check finding". 0 and 1 are findings the caller acts on. 2 means the check itself did not
run, which a gate must not silently read as either answer. Cases include no git repository, an
unresolvable target ref, a receipt that cannot be read off disk, and a missing backend binary.

Every unexpected failure reports 2 as well, since a crash is the check not having run rather than a
verdict of not covered. `status` reports rather than gating, so it is 0 whether or not the content
is covered. It is 2 only when it could not run at all.
"""

import argparse
import errno
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))
from git_env import GIT_LOCATION_VARS
from run_deadline import run_with_deadline

RECEIPT_VERSION = 2
RECEIPT_NAME = "local-review-receipt.json"
# Kept in the git directory rather than the working tree, so staging the tree does not stage these.
STAGING_INDEX_PREFIX = "local-review-index."
STAGING_OBJECTS_PREFIX = "local-review-objects."
REPORT_PREFIX = "local-review-report."
REPORT_SUFFIX = ".txt"
PART_REPORT_NAME = re.compile(
    r"(?P<split>.+)\.part-(?P<part>\d+)-of-(?P<parts>[1-9]\d*)" + re.escape(REPORT_SUFFIX)
)
REPORT_HEADER = "contentDigest: "
DEFAULT_TARGET = "develop"

EXIT_COVERED = 0
EXIT_NOT_COVERED = 1
EXIT_CANNOT_RUN = 2

# Bounded so a hung git or CLI fails the capture point loudly instead of hanging a push forever.
# Staging the whole working tree is the slowest call here, which is why the git bound is generous.
GIT_TIMEOUT = 300
# Past this, a lock is an abandoned one rather than a held one.
# Longer than any single record, and short enough that a crash does not wedge the tool.
STALE_LOCK_SECONDS = 300
BACKEND_TIMEOUT = 900

# `headless` says whether a hook can run this backend with no agent session attached.
# An agent-driven one is recorded by the session that ran it, since no script can spawn an agent.
BACKENDS = {
    "agent-skill": {"headless": False, "why": "the local-strict-review subagent pass"},
    "coderabbit-cli": {"headless": True, "why": "coderabbit review --agent, structured JSON"},
}


def silence(stream: object) -> None:
    """Point a stream's descriptor at the null device, so a later flush cannot raise.

    Guarded because a stream is not always backed by a descriptor. Embedded in another process, or
    under a test that replaces it, there is nothing to redirect. In those cases the guard against a
    second failure would raise one itself. The descriptor is closed once the duplicate is installed,
    since dup2 leaves the original open and this module is importable into a long-lived process.
    """
    try:
        fd = os.open(os.devnull, os.O_WRONLY)
        try:
            # Suppressing attr-defined here: the parameter is deliberately typed as object.
            # The guard below is what handles a stream carrying no descriptor.
            os.dup2(fd, stream.fileno())  # type: ignore[attr-defined]
        finally:
            os.close(fd)
    except (OSError, ValueError, AttributeError):
        pass


def closed_reader(e: BaseException) -> bool:
    """Whether a write failed because the reader at the other end of a pipe went away.

    POSIX reports that as EPIPE, which Python raises as BrokenPipeError. Windows reports the same
    event as EINVAL on the write, a plain OSError. So testing for the subclass alone misses it
    there, and the interpreter's own shutdown flush then exits 120.
    """
    if isinstance(e, BrokenPipeError):
        return True
    return os.name == "nt" and isinstance(e, OSError) and e.errno == errno.EINVAL


def emit(text: str, stream: object = None) -> None:
    """Write a line, tolerating a reader that closed the pipe before it arrived.

    Every subcommand does its work and then reports, so a reader exiting first has not made the
    command fail. Letting the error propagate would replace a real verdict with a boundary.
    Once the exit code is already decided, it would instead escape as a shutdown flush that exits
    120.

    Absorbing it here rather than at the top level is what keeps each verdict its own. A blanket
    "no verdict yet, so report success" would turn a broken pipe on the diagnostics `check` writes
    into an exit 0. That reads as covered, for a branch that is not.
    """
    target = sys.stdout if stream is None else stream
    try:
        # Suppressing arg-type and union-attr here for the same reason.
        # The stream is typed as object so any writable stand-in is accepted.
        # The guards below are what cover a stand-in that is not writable.
        print(text, file=target)  # type: ignore[arg-type]
        target.flush()  # type: ignore[union-attr]
    except OSError as e:
        if closed_reader(e):
            silence(target)
    except ValueError:
        pass


class CannotRun(Exception):
    """The check could not be performed, as distinct from being performed and failing.

    Raised for an execution boundary the caller must not read as a verdict. Cases include:
    - no git repository
    - a target ref that does not resolve
    - a receipt that cannot be read off disk
    - a backend binary that is not installed
    """


# Cleared from every call's environment unless that call sets them itself.
# A git hook runs with GIT_INDEX_FILE pointing at the commit it is gating, measured on a real pre-commit hook.
# A partial commit points it at a pending index rather than the real one.
# Inheriting that would silently read a different index than the one this branch would push.
INHERITED_REDIRECTS = GIT_LOCATION_VARS


def git(*args: str, root: Path | None = None, env: dict[str, str] | None = None) -> str:
    """Run a git command from `root` and return its stdout, raising CannotRun when git fails.

    Every call names its working directory rather than inheriting the process's own, because git
    reports paths relative to different places depending on the subcommand. So running two of them
    from different directories silently keys a path under a name that does not resolve.

    Decoding is UTF-8 with surrogateescape rather than the locale's encoding. So a path holding a
    non-ASCII byte round-trips to the same name on disk instead of decoding into a name that
    misses. `core.quotePath=false` stops git escaping those bytes before they are ever decoded.
    """
    run_env = {k: v for k, v in os.environ.items() if k not in INHERITED_REDIRECTS}
    run_env.update(env or {})
    try:
        proc = run_with_deadline(
            ["git", "-c", "core.quotePath=false", *args],
            GIT_TIMEOUT,
            cwd=str(root) if root else None,
            env=run_env,
            encoding="utf-8",
            errors="surrogateescape",
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise CannotRun(f"git {' '.join(args)} could not be run ({e})") from e
    if proc.returncode != 0:
        raise CannotRun(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def repo_root() -> Path:
    """The working tree this invocation belongs to."""
    return Path(git("rev-parse", "--show-toplevel").strip())


def git_dir(root: Path) -> Path:
    """This worktree's own administrative directory.

    `--absolute-git-dir` resolves per worktree for a linked worktree, so two tasks in two worktrees
    of one repository never share a receipt or a staging index.
    """
    return Path(git("rev-parse", "--absolute-git-dir", root=root).strip())


def objects_dir(root: Path) -> Path:
    """The object store this worktree actually reads and writes.

    Asked of git rather than joined onto the git directory. A linked worktree's own git directory
    holds no `objects` at all, since the store lives in the common directory shared with every
    other worktree. The fleet runs every task in a linked worktree. Joining the path by hand
    names a directory that does not exist there, which silently attaches nothing as an alternate.
    """
    # `--git-path` alone, without `--path-format=absolute`, because that option needs git 2.31 and
    # `spec/host-tools.json` declares no floor on git at all.
    # The result is relative in a primary checkout and absolute in a linked worktree.
    # Joining an absolute path onto the root yields that absolute path unchanged.
    return root / git("rev-parse", "--git-path", "objects", root=root).strip()


def receipt_path(root: Path) -> Path:
    """Where this worktree's receipt lives.

    Inside the git directory rather than the working tree. So the receipt can never be committed
    by accident, is never picked up as untracked content, and needs no .gitignore entry.
    """
    return git_dir(root) / RECEIPT_NAME


def report_path(root: Path, digest: str) -> Path:
    """Where an `agent-skill` reviewer writes its report over the content `digest` names."""
    return git_dir(root) / f"{REPORT_PREFIX}{digest}{REPORT_SUFFIX}"


def part_report_paths(root: Path, digest: str, parts: int) -> list[Path]:
    """Where each part's reviewer writes its report, for one new split of a pass over `digest`.

    Each call draws a fresh token into the names. So a part report left by an abandoned split of the
    same content can never stand in for a part of this one.
    """
    split = f"{REPORT_PREFIX}{digest}.{secrets.token_hex(4)}"
    return [
        git_dir(root) / f"{split}.part-{part}-of-{parts}{REPORT_SUFFIX}"
        for part in range(1, parts + 1)
    ]


def whole_pass(named: list[Path]) -> list[Path]:
    """The reports of one whole pass, refusing a set that leaves part of it out.

    That is one unsplit report, or every part of one split in part order. The part count comes from
    the names `part_report_paths` gave, so a part the caller forgot is refused.
    """
    matches = [PART_REPORT_NAME.fullmatch(path.name) for path in named]
    if matches == [None]:
        return named
    parts: dict[int, Path] = {}
    splits: set[tuple[str, int]] = set()
    for path, match in zip(named, matches, strict=True):
        if match is None:
            raise CannotRun(
                f"{path} is not a part of a split pass, so it cannot be recorded with another report"
            )
        parts[int(match["part"])] = path
        splits.add((match["split"], int(match["parts"])))
    if len(splits) != 1:
        raise CannotRun("the reports named come from different splits, so they are not one pass")
    _, count = splits.pop()
    wanted = range(1, count + 1)
    missing = ", ".join(str(part) for part in wanted if part not in parts)
    if missing:
        raise CannotRun(
            f"the pass was split into {count} parts and no --report names part {missing},"
            " so nothing shows the whole diff was reviewed"
        )
    return [parts[part] for part in wanted]


def read_report(path: Path, digest: str) -> tuple[str, int]:
    """The report's sha256 and finding count, refusing a report not written for `digest`.

    The first line names the digest the reviewer was handed, and every later non-blank line is one
    finding. So a pass with nothing to report writes the first line alone. A blank line counts as
    nothing, and any other line counts as a finding. That errs toward a count too high rather than
    a clean pass nobody wrote.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError as e:
        raise CannotRun(
            f"no report at {path}, so no review has reported over this content."
            " Record only once the dispatched reviewer has finished and written it"
        ) from e
    lines = raw.decode("utf-8-sig").splitlines()
    header = lines[0].rstrip() if lines else ""
    if not header.startswith(REPORT_HEADER):
        raise CannotRun(f"the report at {path} does not open with a '{REPORT_HEADER}<digest>' line")
    written_for = header.removeprefix(REPORT_HEADER).strip()
    if written_for != digest:
        raise CannotRun(
            f"the report at {path} was written for {written_for[:12] or 'no digest'},"
            f" not for {digest[:12]}, so it reviewed other content"
        )
    findings = sum(1 for line in lines[1:] if line.strip())
    return hashlib.sha256(raw).hexdigest(), findings


def prune_reports(root: Path, keep: set[str]) -> None:
    """Remove every report but those just recorded, which `keep` holds by name.

    A report over content that no longer exists can never be recorded again. Any other is left from
    another pass over this content. Without this, a checkout that outlives many reviews would
    collect the reports of each one.
    """
    for stale in git_dir(root).glob(f"{REPORT_PREFIX}*{REPORT_SUFFIX}"):
        if stale.name not in keep:
            stale.unlink(missing_ok=True)


def ref_exists(ref: str, root: Path) -> bool:
    """Whether `ref` resolves to a commit in this checkout."""
    try:
        git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", root=root)
    except CannotRun:
        return False
    return True


def ref_name_exists(ref: str, root: Path) -> bool:
    """Whether the exact ref name `ref` exists, whether or not it resolves to an object.

    `for-each-ref` lists a ref naming an absent object, on a files or a reftable store alike. It
    also lists refs nested under the name, so only an exact match counts. It skips a symbolic ref
    whose target is gone, which `symbolic-ref` reads instead. It also skips a loose ref file that
    is empty or holds no valid content, which neither command reports. So that file is looked for
    directly. A reftable store holds no loose ref files, so that last check finds nothing there.
    `symbolic-ref -q` exits non-zero for any name that is not a symbolic ref, an absent one
    included. A name `check-ref-format` rejects is never a ref git reads, so it is never looked
    for on disk. There a `..` in it would reach outside the ref store. The file is read with
    `stat` rather than `Path.is_file`, which answers False for a name too long on Python 3.14.
    So only a path that is not there counts as absent. Any other failure, such as a name the
    filesystem rejects as too long, raises CannotRun.
    """
    try:
        git("check-ref-format", ref, root=root)
    except CannotRun:
        return False
    listed = git("for-each-ref", "--format=%(refname)", ref, root=root).splitlines()
    if ref in listed:
        return True
    loose = root / git("rev-parse", "--git-path", ref, root=root).strip()
    try:
        if stat.S_ISREG(loose.stat().st_mode):
            return True
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as e:
        raise CannotRun(f"could not check for a loose ref file at {loose} ({e})") from e
    try:
        git("symbolic-ref", "-q", ref, root=root)
    except CannotRun:
        return False
    return True


def remote_tracking_ref(name: str, root: Path) -> str | None:
    """The exact `refs/remotes/<name>` ref, or None where no ref of that exact name exists.

    `rev-parse` runs its whole resolution list on a full name too, so `refs/remotes/<name>` also
    matches a local branch literally named that. `show-ref --verify` matches the name exactly.
    Raises CannotRun where the ref exists but does not resolve to a commit.

    `show-ref --verify` also rejects a ref whose object is missing, or a symbolic ref whose target
    is gone. Returning None for those would fall through to the as-written step in `target_ref`.
    There a local branch sharing the short name then defines the review scope.
    """
    ref = f"refs/remotes/{name}"
    try:
        git("show-ref", "--verify", "--quiet", ref, root=root)
    except CannotRun:
        if ref_name_exists(ref, root):
            raise CannotRun(
                f"{ref} exists but does not resolve to an object, so the review scope cannot be"
                " determined"
            ) from None
        return None
    if not ref_exists(ref, root):
        raise CannotRun(
            f"{ref} does not resolve to a commit, so the review scope cannot be determined"
        )
    return ref


def target_ref(target: str, root: Path) -> str:
    """The ref a target name means, preferring the remote-tracking one.

    A target that is already a remote-tracking ref as written, such as `upstream/main`, is tried
    first, in its qualified form, before anything else. Without that check first, the
    `origin/<target>` preference below is unconditional and can mis-scope this exact case. If a
    branch literally named `upstream/main` also exists on `origin`, `origin/upstream/main` would
    resolve and win, silently measuring the caller's explicitly named remote against `origin`
    instead.

    Otherwise, `origin/<target>` is tried next as a remote-tracking ref, so an ordinary fleet
    branch name works and so does one holding a slash. Treating any slash as "already a full ref"
    is what an earlier version did. It silently measured a target such as `release/v1` against the
    local branch of that name rather than the remote one. A local branch that has moved on
    then defines the review scope with no error at all.

    A value that resolves only as written is used as written last. That is what lets a
    fork-based flow name another remote's branch even when it is not already a remote-tracking
    ref. An example is a local-only branch checked out from that remote.

    A remote-tracking result is matched by its exact name and returned fully qualified, as
    `refs/remotes/...`. Git resolves a short name such as `upstream/main` against `refs/heads/`
    before `refs/remotes/`. So a local branch literally named that would otherwise define the
    review scope in place of the remote-tracking ref this function chose.

    A target already written as `refs/remotes/...` is not also tried under `origin/`, where a
    branch literally carrying that name would win.
    """
    prefix = "refs/remotes/"
    if target.startswith(prefix):
        names: tuple[str, ...] = (target.removeprefix(prefix),)
    else:
        names = (target, f"origin/{target}")
    for name in names:
        ref = remote_tracking_ref(name, root)
        if ref is not None:
            return ref
    if ref_exists(target, root):
        return target
    tried = " or ".join(f"{prefix}{name}" for name in names)
    raise CannotRun(
        f"no remote-tracking ref of a commit exists at {tried}, and {target} does not resolve"
        " in this checkout, so the review scope cannot be determined"
    )


def merge_base(target: str, root: Path) -> str:
    """The fork point this branch's diff is measured from.

    A merge-base is a fork point rather than a tip, so fetching a newer target does not move it.
    """
    return git("merge-base", target_ref(target, root), "HEAD", root=root).strip()


def _zsplit(out: str) -> list[str]:
    """The non-empty records of a NUL-delimited git output."""
    return [f for f in out.split("\0") if f]


def _ls_files_states(out: str) -> dict[str, set[str]]:
    """Parse `ls-files -s` into path to the set of mode-and-blob states it holds.

    An unmerged path emits one record per stage, so the states are collected into a set rather
    than assigned. Keeping only the last record would silently reduce a conflicted index to one
    side of the conflict. A pass recorded mid-conflict would then cover the resolution.

    The stage number is part of the state whenever it is not the ordinary zero. This is defense
    rather than a fix for a demonstrated case. A review argued that two stages of one conflict can
    carry an identical mode and object. Dropping the stage would collapse them into a state reading
    as no conflict. But no construction produced such a case. Where our side's content equals the
    base, git records no modification and applies the other side's delete cleanly rather than
    conflicting. That was checked against a delete opposite an untouched file, an identical rewrite,
    and a mode-only change. The stage costs nothing to carry, so it stays.
    """
    states: dict[str, set[str]] = {}
    for record in _zsplit(out):
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) >= 3 and path:
            stage = f"{fields[2]}:" if fields[2] != "0" else ""
            states.setdefault(path, set()).add(f"{stage}{fields[0]}:{fields[1]}")
    return states


def base_states(base: str, root: Path) -> dict[str, str]:
    """Every path in the merge-base commit, as its mode-and-blob."""
    states = {}
    for record in _zsplit(git("ls-tree", "-r", "-z", base, root=root)):
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) >= 3 and path:
            states[path] = f"{fields[0]}:{fields[2]}"
    return states


def index_states(root: Path) -> dict[str, set[str]]:
    """Every path in the real index, with every stage it holds.

    The whole index is listed rather than a path list. That also keeps the call clear of the
    argument-length ceiling a branch touching tens of thousands of paths would otherwise hit.
    """
    return _ls_files_states(git("ls-files", "-s", "-z", root=root))


def alternate_entry(path: Path) -> str:
    """One entry for GIT_ALTERNATE_OBJECT_DIRECTORIES, quoted where it has to be.

    The variable holds a list separated by the platform's path separator. So a repository checked
    out under a path containing one would otherwise split into two directories that do not exist.
    Git reads a double-quoted entry as a single path. That was verified rather than assumed. Under
    an object directory holding a colon, the unquoted form fails with "object directory /tmp/...
    does not exist" while the quoted form resolves the object.
    """
    text = str(path)
    return f'"{text}"' if os.pathsep in text else text


def worktree_states(root: Path) -> dict[str, set[str]]:
    """Every path as git would stage it right now, read by actually staging it.

    A throwaway index is seeded from the real one and `git add -A` is run against that. So git
    computes each blob and mode exactly as a real `git add` would, with every filter, attribute,
    and `core.fileMode` setting applied. Seeding from the real index rather than starting empty
    keeps git's cached stat information, so the scan is a refresh rather than a full re-hash.

    Staging writes objects, and those writes are redirected into a throwaway object directory with
    the real store attached as an alternate. So git can still read every existing object, and every
    alternate that store itself chains to, while writing none of its own. Without that redirection
    this read would permanently deposit the content of every untracked file into the repository. An
    unignored `.env` or key file would be among that content. That content would be recoverable long
    afterwards from a command the caller had every reason to believe only looked.

    Both throwaway paths carry a unique name and live in the git directory. A fixed name would let
    two invocations in one worktree delete each other's index mid-read. A name under the
    working tree would be staged as untracked content by the very command being run.

    One requirement this places on the repository is that a `clean` filter has to be deterministic.
    That is because the same content is staged once when a pass is recorded and again when it is
    checked. A filter embedding a timestamp would move the key between two invocations that changed
    nothing.
    """
    gd = git_dir(root)
    real = gd / "index"
    fd, staging = tempfile.mkstemp(dir=str(gd), prefix=STAGING_INDEX_PREFIX)
    os.close(fd)
    objects = tempfile.mkdtemp(dir=str(gd), prefix=STAGING_OBJECTS_PREFIX)
    try:
        if real.is_file():
            shutil.copyfile(real, staging)
        env = {
            "GIT_INDEX_FILE": staging,
            "GIT_OBJECT_DIRECTORY": objects,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": alternate_entry(objects_dir(root)),
        }
        git("add", "-A", "--", ".", root=root, env=env)
        return _ls_files_states(git("ls-files", "-s", "-z", root=root, env=env))
    except OSError as e:
        raise CannotRun(f"the staging index could not be prepared ({e})") from e
    finally:
        Path(staging).unlink(missing_ok=True)
        Path(staging + ".lock").unlink(missing_ok=True)
        shutil.rmtree(objects, onexc=unlink_read_only)


def unlink_read_only(func: object, path: str, exc: BaseException) -> None:
    """An rmtree error handler that removes a read-only file, and swallows anything else.

    git writes every loose object read-only. POSIX unlinks such a file anyway, since that needs
    write access to the directory rather than to the file, but Windows refuses it. The throwaway
    object directory then outlived the read, holding the staged content of every untracked file.
    Any other failure is still swallowed, since this runs in a finally block that must not
    replace the read's own result.
    """
    if func is not os.unlink or not isinstance(exc, PermissionError):
        return
    try:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)
    except OSError:
        pass


def state_mark(index: set[str], work: set[str]) -> str:
    """One path's state, with the working tree's side named separately from the index's.

    A missing index entry contributes nothing rather than a state of its own. That is what keeps
    `git add` invisible to the key. An untracked file, and that same file staged unchanged, both
    read as the working tree's state alone.

    The index is named only where it actually disagrees with the working tree. That naming,
    rather than merging both sides into one set, is what tells staging A over a working tree of B
    apart from the reverse. A plain union renders the two identically while `git commit` pushes a
    different one of them.
    """
    mark = "w:" + ",".join(sorted(work)) if work else "w:absent"
    if index and index != work:
        mark += "|i:" + ",".join(sorted(index))
    return mark


def fingerprints(base: str, root: Path) -> dict[str, str]:
    """Every changed path and the state it is in.

    A path is changed when any of three sides disagrees with the merge base. The sides are:
    - the commit at HEAD
    - the real index
    - the staged working tree

    Comparing states rather than reading a diff listing means renames, deletions, mode changes,
    and submodule bumps are all just a state that differs. There is no per-case handling and no
    rename detection to disable.

    HEAD decides membership and contributes nothing to the mark, which is what callers can rely on
    in both directions. A path already differing from the base by its index and working-tree state
    keeps its mark once HEAD holds that state too. So `git commit` alone never moves the key. That
    holds for `git commit` alone. `git add` on a modified tracked file does move it, by collapsing a
    mark that named the index separately. So the invisible-commit property covers untracked work
    rather than every edit. And a path in the set only because HEAD disagrees with the base leaves
    the set when that undo is committed. So the key does move there. That is correct, since a push
    delivered the change before that commit and delivers the undo after it.

    What this is not is the content a push would deliver, which is HEAD's alone. It moves where a
    push would carry nothing new, staging a modified tracked file being the plainest example. It
    also holds still while HEAD's own content changes under a fixed index and working tree. A caller
    gating a push closes that second gap itself, by testing the working tree against HEAD.
    """
    at_base = base_states(base, root)
    # HEAD is read so content committed and then undone in the tree cannot leave the changed set.
    # `git rm` a committed file and the other three sides all agree it is absent.
    # The commit a push delivers still carries it, emptying the set where it was the only path.
    at_head = base_states("HEAD", root)
    at_index = index_states(root)
    at_work = worktree_states(root)
    out = {}
    for path in {*at_base, *at_head, *at_index, *at_work}:
        base_state = {at_base[path]} if path in at_base else set()
        head_state = {at_head[path]} if path in at_head else set()
        index = at_index.get(path, set())
        work = at_work.get(path, set())
        if index == work == base_state == head_state:
            continue
        out[path] = state_mark(index, work)
    return out


def content_digest(base: str, marks: dict[str, str]) -> str:
    """One digest over the merge base and every changed path's state.

    Paths are hashed in sorted order and a NUL follows every field, so two different path sets
    cannot collide by concatenating to the same string. The digest is derived from the repository
    on every call and never read back from the receipt. That is what makes a hand-edited receipt
    report stale rather than current.
    """
    h = hashlib.sha256()
    h.update(f"v{RECEIPT_VERSION}\0{base}\0".encode())
    for path in sorted(marks):
        h.update(path.encode("utf-8", "surrogateescape"))
        h.update(b"\0")
        h.update(marks[path].encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


# Checked before a receipt is read, so a hand-edited file gives a verdict rather than a traceback.
# Shape rather than presence, because a partial write leaves keys missing.
# A hand edit instead leaves a key holding the wrong type, which a key-only check passes and then crashes on.
RECEIPT_SHAPE = {
    "receiptVersion": int,
    "target": str,
    "mergeBase": str,
    "contentDigest": str,
    "passes": list,
}


def receipt_problems(receipt: object) -> list[str]:
    """What makes this receipt unusable, in reading order, or an empty list where it is fine."""
    if not isinstance(receipt, dict):
        return [f"its root is {type(receipt).__name__} where an object is required"]
    out = []
    for key, want in RECEIPT_SHAPE.items():
        if key not in receipt:
            out.append(f"{key} is missing")
        elif not isinstance(receipt[key], want):
            out.append(f"{key} is {type(receipt[key]).__name__} where {want.__name__} is required")
    version = receipt.get("receiptVersion")
    # The version carries the format rather than the content, so a mismatch either way is unreadable.
    # A newer receipt holds fields this code does not read, and an older one lacks fields it does.
    # Carrying the field and never checking it is the version telling nobody anything.
    if isinstance(version, int) and version != RECEIPT_VERSION:
        out.append(f"receiptVersion is {version} where this script writes {RECEIPT_VERSION}")
    passes = receipt.get("passes")
    # Each pass is later read for its reviewer name and formatted into a message.
    # Reaching that line with a non-string name raises, and a raise is reported as a verdict.
    if isinstance(passes, list):
        for i, entry in enumerate(passes):
            if not isinstance(entry, dict):
                out.append(f"passes[{i}] is {type(entry).__name__} where an object is required")
            elif not isinstance(entry.get("reviewer"), str):
                out.append(f"passes[{i}].reviewer is missing or not a string")
    return out


def read_receipt(root: Path) -> tuple[dict[str, Any] | None, list[str]]:
    """The receipt on disk and what is wrong with it, or (None, []) where there is none.

    A receipt that cannot be read off disk at all, rather than one that parses into something
    unusable, is an execution boundary and raises. The difference matters: unusable content is a
    real answer about coverage, while an unreadable file means this check never ran.
    """
    path = receipt_path(root)
    try:
        if not path.is_file():
            return None, []
        raw = path.read_bytes()
    except OSError as e:
        raise CannotRun(f"the receipt at {path} could not be read ({e})") from e
    # Decoding belongs with parsing rather than with reading.
    # A non-UTF-8 receipt is unusable content, which is a verdict, not a file this process failed to read.
    # Decoding inside the block above would raise UnicodeDecodeError past both handlers and report the boundary code.
    try:
        data: object = json.loads(raw.decode("utf-8") or "{}")
    # ValueError rather than JSONDecodeError, since it also covers UnicodeDecodeError.
    except ValueError as e:
        return None, [f"the receipt does not parse ({e})"]
    problems = receipt_problems(data)
    return (data if isinstance(data, dict) and not problems else None), problems


def current_state(target: str, root: Path) -> tuple[str, str, int]:
    """The merge base, digest, and changed-path count this invocation is talking about."""
    base = merge_base(target, root)
    marks = fingerprints(base, root)
    return base, content_digest(base, marks), len(marks)


def same_target(a: str, b: str) -> bool:
    """Whether two target names mean the same branch.

    A pure name comparison rather than a ref lookup, since this runs on a receipt that may name a
    branch no longer present. Only the `origin/` prefix is optional, matching what `target_ref`
    treats as the default remote, so `develop` and `origin/develop` agree while `main` and
    `upstream/main` stay distinct.
    """
    return a.removeprefix("origin/") == b.removeprefix("origin/")


def covering_passes(
    receipt: dict[str, Any] | None, base: str, digest: str, target: str
) -> list[dict[str, Any]]:
    """The passes in `receipt` that actually cover the current content, which may be none.

    A pass covers the content only when the receipt agrees on all three of target, merge base, and
    digest. The target is checked because a review against one branch says nothing about the same
    branch retargeted at another. The diff under review is a different one there. The target's
    optional `origin/` prefix is ignored, so naming the same branch two ways is not a mismatch.
    """
    if not receipt:
        return []
    if not same_target(str(receipt.get("target")), target):
        return []
    if receipt.get("mergeBase") != base or receipt.get("contentDigest") != digest:
        return []
    return [p for p in receipt.get("passes", []) if isinstance(p, dict) and p.get("reviewer")]


def break_stale_lock(lock: Path) -> bool:
    """Remove `lock` if it is abandoned, reporting whether anything was removed.

    Breaking is done under a second lock of its own, and the staleness is re-read after that
    exclusive claim rather than before it. A plain check-then-unlink races, in this sequence:
    - the observing process can be descheduled between the two
    - the holder can release
    - another process can take a fresh lock
    - the unlink then removes a lock that is legitimately held

    Re-reading under the breaker means the file being removed is still the same abandoned one that
    was observed. That is because a lock taken in between is not old enough to qualify.
    """
    breaker = Path(str(lock) + ".break")
    try:
        fd = os.open(breaker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        # Another process is already breaking it, so this one waits rather than racing alongside.
        return False
    except OSError:
        return False
    try:
        try:
            stat = lock.stat()
        except OSError:
            # Already gone, which is the outcome this function exists to produce.
            return True
        if time.time() - stat.st_mtime <= STALE_LOCK_SECONDS:
            return False
        lock.unlink(missing_ok=True)
        return True
    finally:
        os.close(fd)
        breaker.unlink(missing_ok=True)


def held_lock(path: Path, timeout: float = 10.0) -> int:
    """Take an exclusive lock at `<path>.lock`, or raise once waiting has gone on too long.

    Recording is a read, a merge, and a write, here and in `canonical_review.py`, which guards its
    ledger with this same helper. The replace below is atomic on its own. But two backends
    recording concurrently over one unchanged diff would both read a receipt without the other's
    pass, and the second write would drop it. That is exactly the accumulation this file
    promises. The lock is what makes the promise true rather than usually true.
    """
    lock = Path(str(path) + ".lock")
    deadline = time.monotonic() + timeout
    while True:
        try:
            return os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            # A process killed while holding the lock would block every later record permanently.
            # Nothing would say why, and the only way out would be deleting a file by hand.
            # A lock older than any plausible record is treated as abandoned rather than held.
            if break_stale_lock(lock):
                continue
            if time.monotonic() >= deadline:
                raise CannotRun(f"another process holds {lock} and did not release it") from None
            time.sleep(0.05)
        except OSError as e:
            raise CannotRun(f"{lock} could not be created ({e})") from e


def write_pass(
    root: Path,
    target: str,
    base: str,
    digest: str,
    reviewer: str,
    findings: int | None,
    report_sha256: str | None = None,
) -> dict[str, Any]:
    """Add one backend's pass to the receipt, dropping any pass that no longer covers the content.

    Passes accumulate so a sequence of backends over one unchanged diff builds up on one receipt. A
    pass recorded against a different digest is dropped rather than kept. That is because it
    reviewed content that no longer exists and would otherwise vote for a diff nobody read.

    The file is replaced rather than rewritten in place. So a reader never observes a half-written
    receipt, and a process killed mid-write leaves the previous one intact.
    """
    path = receipt_path(root)
    fd_lock = held_lock(path)
    try:
        return _write_pass_locked(root, target, base, digest, reviewer, findings, report_sha256)
    finally:
        os.close(fd_lock)
        Path(str(path) + ".lock").unlink(missing_ok=True)


def _write_pass_locked(
    root: Path,
    target: str,
    base: str,
    digest: str,
    reviewer: str,
    findings: int | None,
    report_sha256: str | None = None,
) -> dict[str, Any]:
    """The read, merge, and replace that `write_pass` holds the lock around."""
    receipt, _ = read_receipt(root)
    kept = [p for p in covering_passes(receipt, base, digest, target) if p["reviewer"] != reviewer]
    entry: dict[str, Any] = {
        "reviewer": reviewer,
        "recordedUtc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "findings": findings,
    }
    if report_sha256 is not None:
        entry["reportSha256"] = report_sha256
    kept.append(entry)
    out = {
        "receiptVersion": RECEIPT_VERSION,
        "target": target,
        "mergeBase": base,
        "contentDigest": digest,
        "passes": kept,
    }
    path = receipt_path(root)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(out, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return out


def run_coderabbit(base: str, root: Path) -> tuple[int, str]:
    """Run the CodeRabbit CLI over this branch's diff and return the findings count and an error.

    `--agent` is the CLI's documented structured-JSON mode for agent integrations. The base handed
    to it is the merge-base commit itself rather than the target's tip, because the two differ the
    moment the target moves. Reviewing against the tip would cover the reverse of every commit the
    target gained since this branch forked. That is not what the receipt claims.

    The base is passed as `--base-commit`, which the CLI documents as taking a commit hash. It is
    not passed as `--base`, which the CLI documents as taking a branch name. Handing a merge-base
    sha to the branch flag was the earlier mistake here. `--include-untracked` is passed because the
    CLI excludes untracked files by default while this receipt's own scope includes them. Without it
    a pass would claim coverage of files the run never read.

    A completion event is required rather than assumed. A CLI build that does not understand
    `--agent`, or a run truncated part way, emits no findings and exits zero. That would
    otherwise be recorded as a clean review of content nothing read. A completion reporting
    `review_skipped` is refused for the same reason: it is the CLI saying it looked at nothing.

    None of this has been executed against a real CLI on this host. So the invocation follows the
    vendor's documented flag semantics rather than observed behavior, and the backend stays opt-in
    until someone runs it. A rate-limited or errored run likewise returns an error and the caller
    records no pass. That is because the CLI shares its hourly budget with this account's pull
    request reviews, and a budget exhaustion must never look like a review.
    """
    # Only the documented binary name.
    # A bare `cr` is a common short name for unrelated tools.
    # Running whichever one is on PATH with a 900 second budget is not a fallback worth having.
    found = shutil.which("coderabbit")
    if not found:
        raise CannotRun("the coderabbit CLI is not installed, so this backend cannot run")
    # Resolved to an absolute path here, where the lookup happened.
    # The child runs with its working directory set to the repository root instead.
    # A relative PATH entry would otherwise resolve against one directory and execute in another.
    exe = str(Path(found).resolve())
    try:
        proc = run_with_deadline(
            [exe, "review", "--agent", "--base-commit", base, "--include-untracked"],
            BACKEND_TIMEOUT,
            cwd=str(root),
            # The same redirects the rest of the engine refuses to inherit.
            # Run from a hook that sets GIT_INDEX_FILE, the CLI would review the wrong tree.
            env={k: v for k, v in os.environ.items() if k not in INHERITED_REDIRECTS},
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise CannotRun(f"the coderabbit CLI could not be run ({e})") from e
    findings = 0
    complete = False
    error = ""
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            event: object = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type") or event.get("event")
        if kind == "finding":
            findings += 1
        elif kind == "complete":
            # A run that found nothing to look at also completes, reporting review_skipped.
            # Counting that as a review records a clean pass over content nothing read.
            # That is the same false clean the missing-completion case below guards against.
            if str(event.get("status") or "") == "review_skipped":
                error = "the CLI reported review_skipped, so no content was actually reviewed"
            else:
                complete = True
        elif kind == "error":
            error = str(event.get("message") or "the CLI reported an error event")
    if proc.returncode != 0 and not error:
        error = f"the CLI exited {proc.returncode}: {proc.stderr.strip() or 'no error text'}"
    if not error and not complete:
        error = "the CLI emitted no completion event, so the run cannot be treated as a review"
    return findings, error


def resolve_target(explicit: str | None) -> str:
    """The branch this work targets.

    The receipt is never consulted here. Reading the target back out of the receipt and then
    comparing the receipt against it is self-fulfilling. So a branch retargeted after a pass was
    recorded would verify against the branch it used to target and pass. Defaulting `record` from
    the receipt while `check` defaults to the fleet branch would also strand a receipt that can
    never cover. So both resolve the same way.

    An explicitly empty value is rejected rather than treated as absent. That is because a hook
    written as `--target "$VAR"` with the variable unset would otherwise silently gate the wrong
    branch.
    """
    if explicit is None:
        return DEFAULT_TARGET
    if not explicit.strip():
        raise CannotRun("--target was given an empty value, so the review scope is ambiguous")
    return explicit


def cmd_status(args: argparse.Namespace) -> int:
    if args.parts is not None and args.parts < 2:
        raise CannotRun(f"--parts was given {args.parts}, and a split pass has at least 2")
    root = repo_root()
    target = resolve_target(args.target)
    base, digest, changed = current_state(target, root)
    receipt, problems = read_receipt(root)
    passes = covering_passes(receipt, base, digest, target)
    report: dict[str, Any] = {"reportPath": str(report_path(root, digest))}
    if args.parts is not None:
        paths = part_report_paths(root, digest, args.parts)
        report = {"reportPaths": [str(path) for path in paths]}
    emit(
        json.dumps(
            {
                "target": target,
                "mergeBase": base,
                "contentDigest": digest,
                "changedPaths": changed,
                "covered": bool(passes),
                "reviewers": [p["reviewer"] for p in passes],
                "findings": {p["reviewer"]: p.get("findings") for p in passes},
                "receiptProblems": problems,
                **report,
            },
            indent=2,
        )
    )
    # Reports rather than gating, so a caller under `set -e` can run it whatever the answer is.
    return EXIT_COVERED


def cmd_record(args: argparse.Namespace) -> int:
    reviewer: str = args.reviewer
    expected: str = args.expect_digest
    backend = BACKENDS.get(reviewer)
    if backend is None:
        known = ", ".join(sorted(BACKENDS))
        emit(f"unknown reviewer '{reviewer}'. Known backends: {known}", sys.stderr)
        return EXIT_CANNOT_RUN
    if backend["headless"]:
        emit(
            f"'{reviewer}' is headless, so it is recorded by running it rather than by hand."
            f" Use: run --backend {reviewer}",
            sys.stderr,
        )
        return EXIT_CANNOT_RUN
    root = repo_root()
    target = resolve_target(args.target)
    base, digest, changed = current_state(target, root)
    # The digest is read now, and the review finished some time earlier.
    # A format-on-save or a hook autofix in between would otherwise be stamped as reviewed.
    # That is content no reviewer saw, and attesting to it is the one claim this receipt makes.
    # The caller passes back what `status` reported before the pass ran.
    # A mismatch is the content having moved rather than an answer about coverage.
    # The flag is required rather than optional, since an optional guard is the one a caller omits.
    # That omission looks exactly like a pass that was properly bound to its review.
    if expected != digest:
        emit(
            "the content changed between the review and this record, so nothing was recorded.\n"
            f"  reviewed  {expected[:12]}\n"
            f"  now       {digest[:12]}\n"
            "Re-run the review over the current content.",
            sys.stderr,
        )
        return EXIT_CANNOT_RUN
    reports = whole_pass([Path(path) for path in args.report])
    read = [read_report(path, digest) for path in reports]
    findings = sum(count for _, count in read)
    sha256 = ",".join(sha for sha, _ in read)
    out = write_pass(root, target, base, digest, reviewer, findings, sha256)
    prune_reports(root, {path.name for path in reports})
    reviewers = ", ".join(p["reviewer"] for p in out["passes"])
    emit(
        f"recorded {reviewer} over {changed} changed path(s) against {target}"
        f" at {digest[:12]}, {findings} finding(s) from {len(reports)} report(s). Passes now: {reviewers}"
    )
    return EXIT_COVERED


def cmd_check(args: argparse.Namespace) -> int:
    root = repo_root()
    target = resolve_target(args.target)
    base, digest, changed = current_state(target, root)
    # Read before the empty-change answer below, so an unreadable receipt still reports the boundary.
    # Skipping it into a verdict would report covered for a check that never ran.
    receipt, problems = read_receipt(root)
    # A branch holding no net content against its target introduces nothing for a review to read.
    # The digest is then over the empty set, and a receipt against it would attest to nothing.
    # Gating that would demand a review of an empty diff before a push git has nothing to reject.
    # `status` keeps counting recorded passes only, so it reports covered false with changedPaths 0.
    # The two are consistent, since `status` says what is recorded and this says what is left to gate.
    if changed == 0:
        emit(f"No net content against {target}, so there is nothing for a local review to cover.")
        return EXIT_COVERED
    if covering_passes(receipt, base, digest, target):
        return EXIT_COVERED
    emit(
        "No local review covers this branch's current content.\n"
        f"  target        {target}\n"
        f"  changed paths {changed}\n"
        f"  digest        {digest[:12]}",
        sys.stderr,
    )
    if receipt:
        emit(
            f"  receipt       covers {receipt['target']} at {receipt['contentDigest'][:12]},"
            " which is not this content",
            sys.stderr,
        )
    for problem in problems:
        emit(f"  receipt       {problem}", sys.stderr)
    # A receipt naming another branch is a scope disagreement, not a missing pass.
    # The reviewer read a diff against the branch the receipt names, and this check measured another.
    # Printing the ordinary remedy here hands over a line that records a pass over content nobody read.
    # It runs, it succeeds, it replaces the correctly scoped receipt, and the next check passes.
    # So the remedy is withheld and the disagreement is named, since only the caller knows which is right.
    if receipt and not same_target(str(receipt.get("target")), target):
        emit(
            f"\nThe recorded pass was run against {receipt['target']} and this check measured"
            f" {target}, so one of the two is the wrong scope.\n"
            "No record command is offered here on purpose: recording this check's scope would"
            " attest to a change set the review never read.\n"
            f"If this branch does target {target}, the pass was run against the wrong base, and one"
            f" more pass over the diff against {target}, recorded with --target"
            f" {shlex.quote(target)}, clears this.\n"
            f"If it does not target {target}, this check cannot judge it at all, and a caller that"
            " gates on this exit code has to be bypassed rather than satisfied.",
            sys.stderr,
        )
        return EXIT_NOT_COVERED
    # Printed so it runs exactly as it stands.
    # That means the full digest rather than the abbreviated form above, the required
    # --expect-digest present, and no placeholder left to substitute.
    # A placeholder would make the one actionable line here a command nobody can paste.
    # The target is quoted because git permits a ref name to hold shell metacharacters.
    # Confirmed against a real repository for a semicolon, a command substitution, and an ampersand.
    # Interpolating one raw into a line the reader is invited to paste would let a branch name run commands.
    # The caveat rides with the command rather than sitting in a doc, because this is the moment.
    # Nothing here knows which branch the work targets, only which one this invocation measured.
    # A branch based on anything else has a change set this scope does not describe.
    # The line below would then record a pass over paths no reviewer was shown.
    emit(
        "\nRun the local-strict-review pass over this diff, have it write its report to the"
        " path below, and once it has finished, record it:\n"
        f"  python3 scripts/local_review.py record --reviewer agent-skill"
        f" --target {shlex.quote(target)} --expect-digest {shlex.quote(digest)}"
        f" --report {shlex.quote(str(report_path(root, digest)))}\n"
        f"That line records a pass against {target}, which is the branch this check measured rather"
        " than one it discovered. Where the review read this branch against a different base, that"
        " is the wrong scope and the line records content nobody looked at.",
        sys.stderr,
    )
    return EXIT_NOT_COVERED


def cmd_run(args: argparse.Namespace) -> int:
    name: str = args.backend
    backend = BACKENDS.get(name)
    if backend is None:
        known = ", ".join(sorted(k for k, v in BACKENDS.items() if v["headless"]))
        emit(f"unknown backend '{name}'. Headless backends: {known}", sys.stderr)
        return EXIT_CANNOT_RUN
    if not backend["headless"]:
        emit(
            f"'{name}' is {backend['why']}, which only a live agent session can run."
            " Run the pass, then record it with the record subcommand.",
            sys.stderr,
        )
        return EXIT_CANNOT_RUN
    root = repo_root()
    target = resolve_target(args.target)
    base, digest, _ = current_state(target, root)
    findings, error = run_coderabbit(base, root)
    if error:
        emit(f"{name} did not complete, so no pass was recorded: {error}", sys.stderr)
        return EXIT_CANNOT_RUN
    # Re-read the content the backend actually finished against.
    # An edit during a run that takes minutes would otherwise be recorded as reviewed.
    after_base, after_digest, _ = current_state(target, root)
    if (after_base, after_digest) != (base, digest):
        emit(
            f"{name} finished but the content changed during the run,"
            " so no pass was recorded. Re-run it.",
            sys.stderr,
        )
        # The check ran and the honest answer is that nothing covers the content now.
        # Reporting the boundary code would let a gate that warns and continues on 2 wave it through.
        return EXIT_NOT_COVERED
    write_pass(root, target, base, digest, name, findings)
    emit(
        f"recorded {name} against {target} at {digest[:12]}, {findings} finding(s)."
        " A pass records that a review ran, never that the content is clean."
    )
    return EXIT_COVERED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, add_help=True)
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="what covers the current content, as JSON")
    p_status.add_argument(
        "--parts",
        type=int,
        help="name a new split pass's reportPaths, one per part, in place of reportPath",
    )
    p_status.set_defaults(func=cmd_status)

    p_record = sub.add_parser("record", help="record that a backend reviewed the current content")
    p_record.add_argument(
        "--reviewer", required=True, help=f"one of: {', '.join(sorted(BACKENDS))}"
    )
    p_record.add_argument(
        "--expect-digest",
        required=True,
        help="the contentDigest the review was run against, refusing to record if it has moved",
    )
    p_record.add_argument(
        "--report",
        action="append",
        required=True,
        help=(
            "the report the reviewer wrote, normally the reportPath `status` names. Its first line"
            f" is '{REPORT_HEADER}<digest>' and each later non-blank line is one finding."
            " Repeated once per part where the pass was split"
        ),
    )
    p_record.set_defaults(func=cmd_record)

    p_check = sub.add_parser("check", help="exit 0 covered, 1 not covered, 2 could not run")
    p_check.set_defaults(func=cmd_check)

    p_run = sub.add_parser("run", help="execute a headless backend and record its pass")
    p_run.add_argument("--backend", required=True, help="a headless backend, e.g. coderabbit-cli")
    p_run.set_defaults(func=cmd_run)

    for p in (p_status, p_record, p_check, p_run):
        p.add_argument(
            "--target",
            default=None,
            help=(
                f"target branch (default {DEFAULT_TARGET}). Resolved as the remote-tracking ref"
                " <value>, then as origin/<value> unless <value> already starts with"
                " refs/remotes/, else as written, so another remote's branch can be named directly"
            ),
        )

    args = parser.parse_args(argv)
    # Holds the boundary code until a verdict is actually produced.
    # A reader that closes before the command finished then reports that nothing was decided.
    code = EXIT_CANNOT_RUN
    try:
        code = int(args.func(args))
        # Flushed inside the guarded region on purpose.
        # Piping into a reader that exits first leaves the payload sitting in a block buffer.
        # That buffer only fails during interpreter shutdown, which reports 120.
        # The handler below is never reached at all without this flush.
        sys.stdout.flush()
        return code
    except CannotRun as e:
        emit(f"local_review: {e}", sys.stderr)
        return EXIT_CANNOT_RUN
    # A reader that closes early, `| head -1` being the ordinary case, otherwise raises here.
    # It then raises again during the interpreter's own shutdown flush, which exits 120, outside the contract.
    except OSError as e:
        if not closed_reader(e):
            return crashed(e)
        # A backstop only, since `emit` absorbs a closed reader at the point of writing.
        # Reaching here means the failure came from somewhere that does not report through it.
        # Whatever verdict was reached is still the honest answer.
        # Both streams are silenced so the shutdown flush cannot raise on top of it.
        silence(sys.stdout)
        silence(sys.stderr)
        return code
    # A crash is the check not having run, so it reports the boundary code.
    # Falling through to the interpreter's own exit 1 would read as the not-covered verdict.
    except Exception as e:  # noqa: BLE001
        return crashed(e)


def crashed(e: Exception) -> int:
    """Report an unexpected failure and return the boundary code, since the check did not run."""
    emit(f"local_review: unexpected failure ({type(e).__name__}: {e})", sys.stderr)
    return EXIT_CANNOT_RUN


if __name__ == "__main__":
    sys.exit(main())
