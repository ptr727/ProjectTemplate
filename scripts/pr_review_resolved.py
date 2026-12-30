"""A comment left in a review thread that was resolved, which no unresolved count shows.

This is a library module and has no command line, and nothing here makes a call. It reads threads
`pr_review.py` already fetched. That script's digest prints `late_lines`, so `status`, `wait`, and
`merge` show them alike. `reply --late-reply` selects among the threads `late` returns.

A reviewer can answer after the resolve and dispute the fix. The thread stays resolved, so it is
absent from `unresolved=` and from every hold built on open threads. A late reply is a resolved
thread's newest comment, where neither the login running this nor the one that resolved it wrote
that comment. So a thread whose last word is the driver's is silent, whichever fleet login
answered and resolved it. A reviewer that accepts an answer and resolves the thread itself is
silent too, which is how CodeRabbit closes a finding it withdraws. That reading needs none of the
reviewer's wording.

Some late replies are not named:
- One written under the login running this, such as the maintainer's own on a session that runs
  as the maintainer. GitHub gives both the same author.
- An objection followed by a later comment of ours that did not answer it, since only the newest
  comment is read.
- One in a thread its own author resolved, since GitHub gives no time for a resolve.

The lines are a note. They decide no exit code and hold no merge, since a remark that needs no
answer reads the same here as an objection.
"""

from __future__ import annotations

from pr_review_payload import Node
from pr_review_rounds import describe

HEADING = "LATE REPLIES"
FIELDS = (
    "path line resolvedBy{ login } "
    "latest: comments(last:1){ totalCount nodes{ author{login} url viewerDidAuthor } }"
)


def login(actor: Node | None) -> str:
    """The actor's login, or `""`, without the suffix GitHub gives a bot only where it resolves."""
    name: str = (actor or {}).get("login") or ""
    return name.removesuffix("[bot]")


def late_reply(thread: Node) -> Node | None:
    """The newest comment of a resolved thread where it is a late reply, else None."""
    latest = thread.get("latest") or {}
    nodes = latest.get("nodes") or []
    if not thread.get("isResolved") or not nodes or (latest.get("totalCount") or 0) < 2:
        return None
    newest: Node = nodes[-1]
    author = login(newest.get("author"))
    closed_it = author and author == login(thread.get("resolvedBy"))
    return None if newest.get("viewerDidAuthor") or closed_it else newest


def late(threads: list[Node]) -> list[Node]:
    """The threads of `threads` whose newest comment is a late reply."""
    return [t for t in threads if late_reply(t) is not None]


def late_lines(threads: list[Node], owner: str, repo: str, num: int) -> list[str]:
    """The note naming each late reply by its finding and its link, or nothing where none is."""
    found = [(t, reply) for t in threads if (reply := late_reply(t)) is not None]
    if not found:
        return []
    note = (
        f"  {HEADING} ({len(found)}): someone else commented last in each resolved thread below, "
        "which `unresolved=` does not count. Read each reply whole, since it can dispute the fix. "
        f"Answer an objection with `reply {num} --repo {owner}/{repo} --late-reply --match "
        "<words of the finding> --body <answer>`. A remark needs no answer. This note decides no "
        "exit code and holds no merge"
    )
    lines = [note]
    for thread, reply in found:
        by = login(reply.get("author")) or "an unnamed author"
        lines += [f"    {describe(thread)}", f"      reply by {by}: {reply.get('url')}"]
    return lines
