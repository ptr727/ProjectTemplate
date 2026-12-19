"""A develop -> main promotion's constituent pull requests, read for green Dependabot bumps.

This is a library module and has no command line. Merge Gate item 2 counts a Dependabot pull
request as covered where it changed only manifests and lockfiles and merged into `develop` green.
`pr_review_rounds.coverage` reads one pull request's own rounds, so nothing there can see such a
bump. This module reads the promotion's commits back to the pull requests that landed them. Each
path only such bumps changed is then taken out of what a round's file table has to meet. Where
that table names some changed files, an attested pass reads `local` if the rest were read.

It is also where the gate reaches `pr_review_closing.py`, which holds a promotion whose body leaves
out an issue its range's `Closes on promotion:` lines name. `attach` reads that set beside the bumps.
`verdict` adds that hold, and the body's findings hold, to the exit `status` and `wait` return.

The manifests are what the fleet's Dependabot ecosystems name as a manifest or a lockfile. A
workflow or a Dockerfile is also bumped, and is left out on purpose, since either runs as written.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import NamedTuple

import pr_review_closing as closing
import pr_review_copilot as adapter
import pr_review_findings as findings
import pr_review_rounds as rounds
from pr_review_checks import head_commit
from pr_review_closing import DEVELOP, landing, promotes, walk

BUMPS_KEY = "_dependabotBumps"
OMITTED_KEY = "_omittedReads"
DEPENDABOT = "dependabot"
MANIFEST = re.compile(
    r"pyproject\.toml|uv\.lock|requirements[^/]*\.txt|Directory\.Packages\.props"
    r"|packages\.lock\.json|dotnet-tools\.json"
)

Q_CONSTITUENTS = """
query($o:String!,$r:String!,$n:Int!,$after:String){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ headRefOid
    commits(first:50, after:$after){ totalCount pageInfo{ hasNextPage endCursor } nodes{ commit{ oid
      associatedPullRequests(first:5){ nodes{ number baseRefName mergeCommit{ oid }
        author{ login }
        files(first:100){ pageInfo{ hasNextPage } nodes{ path } }
        headRefOid commits(last:1){ nodes{ commit{ oid statusCheckRollup{ state } } } }
      }} parents(first:1){ nodes{ oid } }
    }}}
  }}}
"""
Q_DEVELOP = """
query($o:String!,$r:String!,$n:Int!,$after:String){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ headRefOid baseRefName
    comments(last:100){ nodes{ author{login} authorAssociation body isMinimized } }
    reviews(first:100, after:$after){ pageInfo{ hasNextPage endCursor }
      nodes{ author{login} commit{oid} submittedAt body comments{ totalCount } } } }}}
"""


class Bumps(NamedTuple):
    """The paths only green bumps changed, or why none can be, and each path's last changer (`last`)."""

    paths: frozenset[str] = frozenset()
    numbers: tuple[int, ...] = ()
    why: str = ""
    last: tuple[tuple[str, int], ...] = ()


def is_manifest(path: str) -> bool:
    """Whether `path`'s file name is a dependency manifest or lockfile's."""
    return MANIFEST.fullmatch(path.rsplit("/", 1)[-1]) is not None


def green_bump(landed: dict, paths: set[str]) -> bool:
    """Whether a merged pull request is Dependabot's, manifests and lockfiles only, and green.

    Dependabot is GraphQL's Bot login, which REST spells `dependabot[bot]`. Green is the head's
    whole rollup rather than its required checks alone, since which checks were required when it
    merged is not on the payload. A failing optional check therefore sends the bump to the
    maintainer, the safe side of that gap.
    """
    author = landed.get("author") or {}
    rollup = head_commit(landed).get("statusCheckRollup") or {}
    return (
        author.get("login") == DEPENDABOT
        and all(is_manifest(p) for p in paths)
        and rollup.get("state") == "SUCCESS"
    )


def read_bumps(commits: list[dict]) -> Bumps:
    """The paths only green bumps changed across `commits`, each read to its landing pull request.

    A path any other pull request changed stays out, since that change needs its own evidence.
    One commit that cannot be read back withdraws the whole reading, a direct push among them.
    So does a pull request whose file list runs past its page, since neither can be subtracted.
    So does a commit not the child of the one before, since `last` reads them oldest first.
    """
    bumped, other = set[str](), set[str]()
    bumps, last = dict[int, set[str]](), dict[str, int]()
    for prior, node in zip([None, *map(rounds.commit_oid, commits)], commits):
        landed = landing(node)
        oid = (rounds.commit_oid(node) or "")[:8]
        if landed is None:
            return Bumps(why=f"commit {oid} landed through no pull request into {DEVELOP}")
        if prior and node["commit"].get("parents") != {"nodes": [{"oid": prior}]}:
            return Bumps(why=f"commit {oid} is not the child of the commit listed before it")
        changed, cut = rounds.changed_paths(landed)
        if cut:
            return Bumps(why=f"pull request #{landed.get('number')}'s file list runs past a page")
        paths = set(changed)
        last |= dict.fromkeys(changed, landed["number"])
        if green_bump(landed, paths):
            bumped |= paths
            bumps[landed["number"]] = paths
        else:
            other |= paths
    only = bumped - other
    numbers = tuple(sorted(n for n, p in bumps.items() if p & only))
    return Bumps(frozenset(only), numbers, last=tuple(last.items()))


def eligible(pr: dict) -> bool:
    """Whether this head is a promotion a round covers, reading `none`, its whole list in view."""
    return (
        promotes(pr)
        and bool(rounds.head_reviews(pr))
        and rounds.coverage(pr)[0] == "none"
        and not rounds.changed_paths(pr)[1]
        and not rounds.files_unread(pr)
        and not rounds.reviews_truncated(pr)
    )


def constituents(
    pr: dict, owner: str, repo: str, num: int, follow: Callable[..., Iterator[dict]]
) -> Bumps:
    """The bumps a promotion's commits show, or why none can be counted, per `closing.walk`."""
    commits, _, why = walk(pr, follow, Q_CONSTITUENTS, owner, repo, num)
    return Bumps(why=why) if why else read_bumps(commits)


def attach(
    pr: dict, owner: str, repo: str, num: int, follow: Callable[..., Iterator[dict]]
) -> dict:
    """Attach a promotion's bumps under `BUMPS_KEY` and its closing set beside them, and return `pr`.

    Only a head otherwise reading `none` costs the bumps' walk. Every open promotion costs the
    closing set's, which `pr_review_closing.attach` states, and `develop_reads` says what it costs.
    """
    if eligible(pr):
        bumps = pr[BUMPS_KEY] = constituents(pr, owner, repo, num, follow)
        if not bumps.why and (left := omitted(pr, bumps.paths)):
            pr[OMITTED_KEY] = develop_reads(left, dict(bumps.last), owner, repo, follow)
    return closing.attach(pr, owner, repo, num, follow)


def omitted(pr: dict, gone: frozenset[str]) -> tuple[str, ...]:
    """The changed files outside `gone` that the newest head round's own table leaves out.

    Empty where the head has no attestation, a refusal, no table, or a row naming no changed path."""
    refusal = rounds.refusing_review(pr)
    tabled = [n for n in rounds.head_reviews(pr) if rounds.reading(n).table is not None]
    if not (tabled and rounds.attested(pr)) or (refusal and not rounds.excluded_refusal(refusal)):
        return ()
    nodes = [n for n in (pr.get("files") or {}).get("nodes") or [] if n.get("path") not in gone]
    changed = [n["path"] for n in nodes if n.get("path")]
    table = rounds.reading(rounds.newest_of(tabled) or {}).table or ()
    named = adapter.rows_left(table, changed, gone)
    left = [p for p in changed if not any(adapter.row_names(e, p) for e in named)]
    if not rounds.table_matches(named, [p for p in changed if p not in left]):
        return ()
    return tuple(p for p in left if p not in adapter.left_out(named, nodes))


def read_on(dev: dict, path: str) -> bool:
    """Whether `dev`'s merged head is attested, or a round there tables `path` and names no finding."""
    return rounds.attested(dev) or (
        not rounds.partial_on_record(dev)
        and any(
            any(adapter.row_names(e, path) for e in found.table or ())
            and not (found.listed or found.entries or found.verdict == "flagging")
            and not (n.get("comments") or {}).get("totalCount")
            and all(v == 0 for v in found.counts.values())
            for n, found in ((n, rounds.reading(n)) for n in rounds.head_reviews(dev))
        )
    )


def develop_reads(
    left: tuple[str, ...], last: dict[str, int], owner: str, repo: str, follow: Callable
) -> tuple[bool, str]:
    """Whether the pull request last changing each file in `left` read it, one read each, and why."""
    by: dict[int, list[str]] = {}
    for path in left:
        if path not in last:
            return False, f"no pull request in the promotion's commits changed {path}"
        by.setdefault(last[path], []).append(path)
    for number, paths in sorted(by.items()):
        try:
            pages = list(follow(Q_DEVELOP, owner, repo, number, "reviews"))
            nodes = [n for page in pages for n in page["reviews"]["nodes"]]
            unread = [p for p in paths if not read_on({**pages[0], "reviews": {"nodes": nodes}}, p)]
        except (SystemExit, IndexError) as exc:
            return False, f"#{number}, which last changed {paths[0]}, could not be read: {exc}"
        if unread:
            return False, f"#{number}, which last changed {unread[0]}, shows no read of it"
    numbers = ", ".join(f"#{n}" for n in sorted(by))
    return True, f"the {len(left)} file(s) it leaves out were read where last changed ({numbers})"


def verdict(pr: dict, code: int) -> int:
    """The exit `status` and `wait` return: `code`, with the closing-set and findings holds beside it."""
    return findings.report(pr, closing.report(pr, code))


def coverage(pr: dict) -> tuple[str, str]:
    """`pr_review_rounds.coverage`, with a promotion's green Dependabot bumps counted as covered.

    A `none` becomes `dependabot` where only such bumps changed every changed file. It does
    too where a round's file table names exactly what is left once those are taken out. It
    becomes `local` where `OMITTED_KEY` shows every file the head's table leaves out read. Every
    other reading stands, and a promotion that cannot be read back says why beside its `none`.
    """
    state, why = rounds.coverage(pr)
    bumps = pr.get(BUMPS_KEY)
    if state != "none" or bumps is None:
        return state, why
    if bumps.why:
        return state, f"{why}, and no Dependabot bump can be counted: {bumps.why}"
    files = pr.get("files") or {}
    nodes = files.get("nodes") or []
    kept = [n for n in nodes if n.get("path") not in bumps.paths]
    if len(kept) == len(nodes):
        return local(pr, why)
    numbers = ", ".join(f"#{n}" for n in bumps.numbers)
    note = f"{len(nodes) - len(kept)} changed only by green Dependabot bumps ({numbers})"
    if not kept:
        return "dependabot", f"every changed file is one of {note}"
    state, reason = rounds.table_cover({**pr, "files": {**files, "nodes": kept}}, bumps.paths)
    return ("dependabot", f"{reason}, with {note} left out") if state else local(pr, reason, note)


def local(pr: dict, why: str, note: str = "") -> tuple[str, str]:
    """`local` where `OMITTED_KEY` shows each file the head's table leaves out read, else `none`."""
    read, said = pr.get(OMITTED_KEY) or (False, "")
    why += (f", with {note} left out" if note else "") + (f", and {said}" if said else "")
    passed = f"an attested local pass recorded {rounds.attestation(pr)} finding(s), and {why}"
    return ("local", passed) if read else ("none", why)
