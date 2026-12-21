"""A `version.json` floor move made in a commit carrying an agent attribution line.

The floor is the `major.minor` the file's `version` opens with, and GOVERNANCE.md "Release Model" makes it the maintainer's to move.
An agent commits under the maintainer's own identity, so the author never tells the two apart.
An attribution line, a `Co-authored-by` trailer or a "Generated with" line, is the one signal a commit keeps.
Each such commit is DRIFT until a driftNote naming (version.floor-agent) acknowledges it by its SHA as a code span.
A root commit and a merge commit are not read, and a commit creating the file moves no floor, since its parent holds none.
"""

import json
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from audit_dependabot import stale_exemptions
from audit_pins import _listed
from secret_names import contents_text

PATH = "version.json"
CHECK_ID = "version.floor-agent"
PAGE = 100
FLOOR = re.compile(r"v?(\d+)\.(\d+)")
AGENTS = ("claude", "anthropic", "copilot", "codex", "openai", "opencode")
AGENT_LINE = re.compile(
    r"^(?:co-authored-by:|(?:[^\x00-\x7f]+ ?)?(?-i:Generated with)\b)"
    rf"[^\n]*\b(?:{'|'.join(AGENTS)})\b",
    re.IGNORECASE | re.MULTILINE,
)
ACK = re.compile(r"`([0-9a-f]{7,40})`")

Finding = tuple[str, str]
Move = tuple[str, str, str, str]
Reader = Callable[[str], str | None]


def floor(text: str | None) -> str | None:
    """The `major.minor` a version.json text's `version` opens with, or None where it holds none."""
    if text is None:
        return None
    try:
        match = FLOOR.match(json.loads(text)["version"])
    except (ValueError, KeyError, TypeError):
        return None
    return f"{match.group(1)}.{match.group(2)}" if match else None


def agent_authored(message: str) -> bool:
    """Whether a commit message carries a `Co-authored-by` trailer or a "Generated with" line naming a coding agent.

    A "Generated with" line opens its own line, capitalized, with at most an emoji before it.
    """
    return AGENT_LINE.search(message) is not None


def moves(commits: Iterable[dict[str, Any]], read: Reader) -> list[Move]:
    """`(sha, date, before, after)` for each single-parent commit in `commits` whose agent attribution line rides on a floor move.

    `commits` is the commits API's listing, and `read(sha)` answers version.json's text at a commit, or None where it is absent.
    """
    out: list[Move] = []
    for commit in commits:
        parents, detail = commit["parents"], commit["commit"]
        if len(parents) != 1 or not agent_authored(detail["message"]):
            continue
        before, after = floor(read(parents[0]["sha"])), floor(read(commit["sha"]))
        if before and after and before != after:
            date = detail["committer"]["date"][:10]
            out.append((commit["sha"], date, before, after))
    return out


def findings(moved: list[Move], ground: str, spans: Sequence[list[str]]) -> list[Finding]:
    """DRIFT for each move no acknowledgement covers, and for each driftNote's acknowledgements covering none.

    `spans` holds each driftNote's acknowledged SHAs.
    """
    shas = [sha for sha, *_ in moved]
    stale, acked = stale_exemptions(
        spans,
        set(shas),
        CHECK_ID,
        "commit(s) the check",
        lambda ack: next((sha for sha in shas if sha.startswith(ack)), ack),
        ack=f"does not detect on {ground}. Correct each SHA, or drop it, unless its commit has yet to reach {ground}",
    )
    out: list[Finding] = []
    for sha, date, before, after in moved:
        if sha in acked:
            continue
        text = (
            f"version-floor: {PATH} on {ground} moved its floor {before} -> {after} in {sha[:7]} ({date}), "
            "a commit carrying an agent attribution line, and the floor is the maintainer's to move. "
            f"Once he confirms it, acknowledge `{sha[:7]}` in a driftNote naming ({CHECK_ID})"
        )
        out.append(("DRIFT", text))
    return out + stale


def history(slug: str, ref: str, gh: Callable[[str], Any]) -> list[dict[str, Any]]:
    """Every commit touching version.json reachable from `ref`, newest first, read a page at a time."""
    commits: list[dict[str, Any]] = []
    page = 1
    while True:
        path = f"repos/{slug}/commits?path={PATH}&sha={ref}&per_page={PAGE}&page={page}"
        batch = _listed(gh, path)
        commits += batch
        if len(batch) < PAGE:
            return commits
        page += 1


def check(
    run: Any,
    gh: Callable[..., Any],
    spanned_notes: Callable[..., tuple[list[Finding], list[list[str]]]],
    read_baseline_file: Callable[[str, str, str], Any],
) -> list[Finding]:
    """The registered check on a read tree, with spec/audit.py's readers and driftNote helper passed in.

    A tree with no root version.json has no moves, so each acknowledgement there is stale.
    """
    if run.tree is None:
        return []
    out, spanned = spanned_notes(run.entry, CHECK_ID, ACK, "commit SHA")
    if PATH not in run.tree:
        return out + findings([], run.ground, spanned)
    texts: dict[str, str | None] = {}

    def read(sha: str) -> str | None:
        if sha not in texts:
            texts[sha] = contents_text(read_baseline_file(run.slug, sha, PATH))
        return texts[sha]

    return out + findings(moves(history(run.slug, run.ref, gh), read), run.ground, spanned)
