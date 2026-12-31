"""The review rounds on a pull request, read off one GraphQL payload, for the gate in `pr_review.py`.

This is a library module and has no command line. `pr_review.py` imports it as a sibling, which
works from any working directory because Python puts the running script's own directory on
`sys.path`. It reads reviews, comments, threads, the request state, the reviewer's history, and the
local attestation. Each read takes a payload already fetched, and nothing here makes a call. What a
reviewer's body says is still `pr_review_copilot.py`'s, reached here through `reading`.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pr_review_copilot as adapter
import pr_review_tables as tables
from pr_review_bot import bot_entry
from pr_review_copilot import first_comment
from pr_review_excerpt import thread_words
from pr_review_payload import FILES_UNREAD, Node, default_branch, trusted_comment_nodes

# Read from the vocabulary, so a login rename is one edit that the reader and the queries share.
REVIEWER: str = adapter.VOCABULARIES["copilot"]["login"]
CODERABBIT_LOGIN: str = adapter.VOCABULARIES["coderabbit"]["login"]
QODO_LOGIN: str = adapter.VOCABULARIES["qodo"]["login"]
OTHER_REVIEWERS = (CODERABBIT_LOGIN, QODO_LOGIN)
KNOWN_REVIEWERS = (REVIEWER, *OTHER_REVIEWERS)
thread_author = adapter.thread_author

# A login that reads as this reviewer without being the spelling every query filters on.
# `copilot-swe-agent` is the coding agent and does not match.
READS_AS_REVIEWER = re.compile(r"copilot.*review", re.IGNORECASE)
ATTESTATION = re.compile(
    r"^<!-- fleet-local-review: head=([0-9a-f]{40}) base=(\S+) findings=(\d+|unknown) -->$",
    re.MULTILINE,
)
ACK_MARKER = "<!-- fleet-shape-ack: fingerprint={} -->"
CARRIED_PARTIAL = "an earlier round states partial coverage"


def reviewer_requested(pr: Node) -> bool:
    """True where the reviewer sits in the pending request set."""
    return any(
        (n.get("requestedReviewer") or {}).get("login") == REVIEWER
        for n in ((pr.get("reviewRequests") or {}).get("nodes") or [])
    )


def history_entry(number: int, node: Node, kind: str) -> tuple[int, Node]:
    """One reviewer review or comment in the shape `copilot_history` returns, stamped and tagged."""
    stamp = node.get("submittedAt" if kind == "review" else "createdAt") or ""
    return number, {**node, "_at": stamp, "_kind": kind}


def newest_first(entries: list[tuple[int, Node]]) -> list[tuple[int, Node]]:
    """History entries ordered newest first, the order `quota_signal` reads its first entry in."""
    return sorted(entries, key=lambda pair: pair[1]["_at"], reverse=True)


def copilot_bot_id(history: list[tuple[int, Node]]) -> str | None:
    """The Copilot reviewer bot's node id from an already-fetched history, or None."""
    for _number, entry in history:
        if entry.get("_kind") != "review":
            continue
        bot_id: str | None = (entry.get("author") or {}).get("id")
        if bot_id:
            return bot_id
    return None


def quota_signal(history: list[tuple[int, Node]]) -> tuple[int, Node] | None:
    """The reviewer's newest activity anywhere in this repository where it is a quota refusal.

    Returned paired with the pull request number it came from, else None. A genuine review or a
    later plain comment since the refusal spends it.
    """
    newest = history[0] if history else None
    return newest if newest and quota_refusal(newest[1]) else None


def standing_quota(
    history: list[tuple[int, Node]], pr: Node, number: int
) -> tuple[int, Node] | None:
    """`quota_signal` over `history` as this pull request's own read leaves it, or None.

    None where a genuine round covers the head. This pull request's reviews are merged in, so a
    review of it submitted after the refusal answers that refusal.
    """
    if reviewed_head(pr):
        return None
    own = [history_entry(number, n, "review") for n in reviewer_nodes(pr, "reviews")]
    return quota_signal(newest_first([*history, *own]))


def rate_limited_by(pr: Node, login: str) -> str | None:
    """The service a tracked reviewer's newest comment or review names as rate limiting it, or
    None.
    """
    nodes = reviewer_nodes(pr, "comments", login) + reviewer_nodes(pr, "reviews", login)
    if not nodes:
        return None
    newest = max(nodes, key=lambda n: n.get("createdAt") or n.get("submittedAt") or "")
    return reading(newest, login).rate_limited


def newest_request_event(pr: Node) -> str | None:
    """The id of the newest review-request event naming the reviewer, or None where there is none."""
    ids = [
        n.get("id")
        for n in ((pr.get("timelineItems") or {}).get("nodes") or [])
        if (n.get("requestedReviewer") or {}).get("login") == REVIEWER
    ]
    return ids[-1] if ids else None


def request_recorded(before: Node, after: Node) -> bool | None:
    """Whether a review request that returned success left anything on the pull request.

    True where the reviewer sits in the pending set afterwards, or a review-request event naming it
    is newer than the newest one read before. False where neither holds, the shape an exhausted
    Copilot allowance leaves. None where either field is missing or the login is spelled otherwise.
    """
    if after.get("reviewRequests") is None or after.get("timelineItems") is None:
        return None
    nodes = after["reviewRequests"].get("nodes") or []
    nodes = nodes + (after["timelineItems"].get("nodes") or [])
    for n in nodes:
        login = (n.get("requestedReviewer") or {}).get("login") or ""
        if login != REVIEWER and READS_AS_REVIEWER.search(login):
            return None
    if reviewer_requested(after):
        return True
    return newest_request_event(after) != newest_request_event(before)


def reviewer_nodes(pr: Node, field: str, login: str = REVIEWER) -> list[Node]:
    """This login's own nodes under `field`, oldest first as the API returns them."""
    return [
        n
        for n in ((pr.get(field) or {}).get("nodes") or [])
        if (n.get("author") or {}).get("login") == login
    ]


def is_open(pr: Node) -> bool:
    """True where the pull request is open, a payload naming no state read as open."""
    state: str | None = pr.get("state", "OPEN")
    return state == "OPEN"


def commit_oid(node: Node) -> str | None:
    """The oid of the commit this node carries, or None where the payload names none."""
    return (node.get("commit") or {}).get("oid")


def page_flag(pr: Node, field: str, key: str) -> bool:
    """One `pageInfo` flag of the connection under `field`, false where the payload omits it."""
    return bool(((pr.get(field) or {}).get("pageInfo") or {}).get(key))


def head_nodes(pr: Node, nodes: list[Node]) -> list[Node]:
    """The nodes carrying the current head's commit, in the order given."""
    head = pr["headRefOid"]
    return [n for n in nodes if commit_oid(n) == head]


def answered_outside_review(pr: Node) -> Node | None:
    """The reviewer's newest plain comment, where it postdates its newest formal review."""
    comments = reviewer_nodes(pr, "comments")
    # A blind review window leaves no honest baseline to date a comment against, so report nothing.
    if not comments or window_blind(pr, "reviews"):
        return None
    newest = max(comments, key=lambda n: n.get("createdAt") or "")
    reviews = reviewer_nodes(pr, "reviews")
    latest_review = max((n.get("submittedAt") or "" for n in reviews), default="")
    return newest if (newest.get("createdAt") or "") > latest_review else None


def window_blind(pr: Node, field: str, login: str = REVIEWER) -> bool:
    """True where this login's own nodes can sit behind the window, so the view cannot decide.

    `login` defaults to the fully-modeled reviewer. Nodes arrive in creation order, so one of this
    login's in view bounds every hidden one as older. `hasPreviousPage` says whether anything is
    back there at all.
    """
    return page_flag(pr, field, "hasPreviousPage") and not reviewer_nodes(pr, field, login)


def threads_truncated(pr: Node) -> bool:
    """True where `reviewThreads(first:100)` cut off before the actual thread count."""
    return page_flag(pr, "reviewThreads", "hasNextPage")


def reviews_truncated(pr: Node) -> bool:
    """True where a `reviews` connection reached a reader with its older rounds unread.

    `gql` pages every read whole, so this holds only for a payload built around it. A gate still
    fails closed on it, since a partial round in an unread page would otherwise pass unseen.
    """
    return page_flag(pr, "reviews", "hasPreviousPage")


def refusal_of(node: Node) -> str:
    """The review's body where the adapter reads it as a refusal, otherwise empty."""
    body = node.get("body") or ""
    return body if reading(node).refusal != "none" else ""


def quota_refusal(node: Node) -> bool:
    """True where a refusal on this node names the account quota rather than another cause."""
    return reading(node).refusal == "quota"


def possible_quota(node: Node) -> bool:
    """True where a refusal on this node names an error rather than any cause."""
    return reading(node).refusal == "error"


def excluded_refusal(node: Node) -> bool:
    """True where a refusal on this node says every changed file is in Copilot's default exclusions.

    It says nothing about the content, so a local pass can cover what no Copilot round ever will.
    """
    return reading(node).refusal == "excluded"


def stopping_refusal(pr: Node) -> Node | None:
    """The reviewer's newest review on any head, where it is a quota refusal or an error."""
    if answered_outside_review(pr):
        return None
    newest = newest_of(reviewer_nodes(pr, "reviews"))
    if newest is None or not (quota_refusal(newest) or possible_quota(newest)):
        return None
    return newest


def refusing_review(pr: Node) -> Node | None:
    """The reviewer's newest review carrying the current head, where that review is a refusal."""
    newest = newest_of(head_nodes(pr, reviewer_nodes(pr, "reviews")))
    return newest if newest is not None and refusal_of(newest) else None


def newest_of(nodes: list[Node]) -> Node | None:
    """The newest of these nodes by submission time, the later arrival winning a tie.

    `reviewer_nodes` returns oldest first and GitHub often stamps two rounds with the same second,
    so position breaks the tie. A node with no timestamp sorts oldest. Shared so `effort=` and
    `overview=` describe the same round.
    """
    if not nodes:
        return None
    return max(enumerate(nodes), key=lambda pair: (pair[1].get("submittedAt") or "", pair[0]))[1]


def head_reviews(pr: Node) -> list[Node]:
    """The reviewer's own reviews that cover the current head, refusals excluded.

    A refusal is a formal review with the head's commit and no threads, so it satisfies every check
    a clean pass does. One list serves coverage and the round count.
    """
    return [n for n in head_nodes(pr, reviewer_nodes(pr, "reviews")) if not refusal_of(n)]


def reviewed_head(pr: Node) -> bool:
    """True where one of the reviewer's own reviews covers the current head's commit."""
    return bool(head_reviews(pr))


def head_review_done(pr: Node, min_rounds: int) -> bool:
    """True once a round past position `min_rounds` in the reviewer's own history covers the head.

    Positions are read off `reviewer_nodes(pr, "reviews")`, every review on any head, refusals
    included, oldest first, the list `status` counts for `rounds=`. One list is walked so the round
    satisfying `min_rounds` is the round satisfying coverage. A push adds to the list rather than
    resetting it, so positions stay valid when the head moves. Passing 0 reduces to `reviewed_head`.
    """
    revs = reviewer_nodes(pr, "reviews")
    head = pr["headRefOid"]
    return any(
        i >= min_rounds and commit_oid(n) == head and not refusal_of(n) for i, n in enumerate(revs)
    )


def review_effort(pr: Node) -> tuple[str, str]:
    """The newest head review's effective effort and selection source."""
    newest = newest_of(head_reviews(pr))
    if newest is None:
        return "unknown", "unknown"
    found = reading(newest)
    return found.effort, found.effort_source


def files_unread(pr: Node) -> bool:
    """Whether the changed-file list is to be read again before a file table is matched to it."""
    files = pr.get("files") or {}
    if files.get(FILES_UNREAD):
        return True
    return not files.get("nodes") and any(
        reading(n).table is not None for n in reviewer_nodes(pr, "reviews")
    )


def open_threads(threads: list[Node]) -> list[Node]:
    """Every unresolved thread, whoever opened it, since each one blocks a ruleset-gated merge."""
    return [t for t in threads if not t.get("isResolved")]


def changed_paths(pr: Node) -> tuple[list[str], bool]:
    """The paths this pull request changes, and whether that list is incomplete."""
    files = pr.get("files") or {}
    paths = [n.get("path") or "" for n in (files.get("nodes") or [])]
    return [p for p in paths if p], page_flag(pr, "files", "hasNextPage")


def reviewer_login_drift(pr: Node) -> list[str]:
    """Logins that read as this reviewer without being the spelling every query filters on."""
    logins = {
        (n.get("author") or {}).get("login") or ""
        for field in ("reviews", "comments")
        for n in ((pr.get(field) or {}).get("nodes") or [])
    }
    return [
        f"reviewer login: {login}, where every query here filters on {REVIEWER}"
        for login in sorted(logins)
        if login != REVIEWER and READS_AS_REVIEWER.search(login)
    ]


def thread_ids(pr: Node) -> tuple[str, ...]:
    """The database id of each thread's first comment, which an overview entry's link names."""
    return tuple(
        str(c["fullDatabaseId"])
        for t in (pr.get("reviewThreads") or {}).get("nodes") or []
        if (c := first_comment(t)).get("fullDatabaseId")
    )


def reading(node: Node, login: str = REVIEWER, pr: Node | None = None) -> adapter.Reading:
    """The adapter's reading of one body, by the vocabulary for its author's login."""
    threads = thread_ids(pr) if pr is not None else None
    nodes = ((pr or {}).get("reviewThreads") or {}).get("nodes") or []
    known = adapter.span_paths(pr or {})
    name, carriers = adapter.LOGINS.get(login, "copilot"), adapter.carriers(nodes, login)
    return adapter.read(node.get("body") or "", name, threads, carriers, known)


def opened_by(pr: Node, node: Node) -> list[Node]:
    """The threads this round opened, by the review id each thread's first comment carries."""
    return [
        t
        for t in (pr.get("reviewThreads") or {}).get("nodes") or []
        if node.get("id")
        and (first_comment(t).get("pullRequestReview") or {}).get("id") == node["id"]
    ]


def shape_hold(pr: Node, oid: str = "") -> tuple[str, list[adapter.Unplaced], bool] | None:
    """The parts the head's rounds leave unplaced, their fingerprint, and whether it is answered.

    None where those rounds place every part. A trusted comment is what answers a fingerprint.
    Passed `oid`, it reads the rounds on that commit instead, as the hold stood while it was the head.
    """
    nodes = head_reviews({**pr, "headRefOid": oid}) if oid else head_reviews(pr)
    parts = list(dict.fromkeys(p for node in nodes for p in reading(node).unplaced))
    if not parts:
        return None
    fp = adapter.fingerprint(parts)
    acked = any(ACK_MARKER.format(fp) in lines for lines in answering_comments(pr))
    return fp, parts, acked


def answering_comments(pr: Node) -> Iterator[list[str]]:
    """The HTML lines of each trusted comment that also carries prose outside code, not a marker alone."""
    for body, lines in trusted_comments(pr):
        if adapter.has_prose(body):
            yield lines


def trusted_comments(pr: Node) -> Iterator[tuple[str, list[str]]]:
    """Each owner's, member's, or collaborator's shown comment body, with its HTML lines outside code."""
    for node in trusted_comment_nodes(pr):
        body = node.get("body") or ""
        yield body, adapter.html_lines(body)


def partial_on_record(pr: Node) -> bool:
    """Whether any Copilot round on the pull request, on any commit, states partial coverage."""
    return any(
        reading(n).coverage == "partial" for n in reviewer_nodes(pr, "reviews") if not refusal_of(n)
    )


def table_cover(
    pr: Node, gone: frozenset[str] = frozenset(), barred: bool = True
) -> tuple[str, str]:
    """Whether a Copilot file table stands in for a missing statement, and the reason either way.

    The head's own table is read first, else the newest round's that carries one (`carried:table`).
    Either counts only where it names exactly the files changed now and no round states partial
    coverage. A file the table may leave out under `adapter.left_out` is left out of that match.
    A row naming a path in `gone` leaves the match too, for a caller that took that file out.
    A row for a changed file noted as possibly not reviewed leaves it standing in for nothing.
    `barred=False` reads the table past a partial round or a cut history, to name its noted rows.
    """
    if barred and partial_on_record(pr):
        return "", "a round on this pull request states partial coverage, so no table stands in"
    if barred and reviews_truncated(pr):
        return "", "the review history runs past the window, so a partial round could sit unseen"
    tabled = [
        n
        for n in reviewer_nodes(pr, "reviews")
        if not refusal_of(n) and reading(n).table is not None
    ]
    own = head_nodes(pr, tabled)
    node = newest_of(own) or newest_of(tabled)
    if node is None:
        return "", "no round carries a file table"
    changed, cut = changed_paths(pr)
    if cut or files_unread(pr) or not changed:
        return "", "the changed-file list is incomplete or empty, so no table can be matched"
    where = (commit_oid(node) or "")[:8] or "a commit this cannot name"
    fit = tables.fit(reading(node), (pr.get("files") or {}).get("nodes") or [], changed, gone)
    why = fit.reason(where)
    if fit.noted or not fit.same_files:
        return "", why
    return ("table" if node in own else "carried:table"), why


def coverage(pr: Node) -> tuple[str, str]:
    """The head's coverage reading and the statement or reason it rests on.

    A statement on a round covering the head decides it, the worst winning, but `unknown` yields to
    an earlier partial. Where none states any, a file table stands in under `table_cover`, then
    an attested local pass under `local_cover`. That pass decides first on a head owed no round
    where `copilot_settled` holds, since the policy then waits on no Copilot reading.
    """
    rounds = head_reviews(pr)
    settled = copilot_settled(pr) and not promotion(pr) and local_cover(pr)
    rank = ("full", "unknown", "partial")
    stated = [(r.coverage, r.coverage_line) for n in rounds if (r := reading(n)).coverage != "none"]
    worst = max(stated, key=lambda s: rank.index(s[0])) if stated else None
    state, why = table_cover(pr, barred=not settled) if rounds and not worst else ("", "")
    said = f"an attested local pass recorded {attestation(pr)} finding(s)"
    local = "local", f"{said}, and {why}" if "possibly not reviewed" in why else said
    if settled:
        return local
    if worst and worst[0] != "unknown":
        return worst
    if rounds and partial_on_record(pr):
        none = (
            "a round on the head states a reading this cannot believe"
            if worst
            else "no round on the head states any"
        )
        return "partial", f"{CARRIED_PARTIAL}, and {none}"
    if worst:
        return worst
    if state:
        return state, why
    return local if local_cover(pr) else ("none", why)


def uncounted_verdict(pr: Node, kind: str = "flagging") -> tuple[str, str] | None:
    """The head round's verdict of `kind` and its headline, where that round counts no finding.

    A flagging round that states no finding and opens no entry or thread names what it flags in
    its headline. It also names it in any findings list or file table beside it. An open thread
    defers the reading. Passed `clean`, it reads a clean round the same way, except one whose
    findings list or file table names a finding. A flagging one still holds, since what it
    flags may be more than its list.
    """
    node = newest_of(head_reviews(pr))
    if node is None:
        return None
    found = reading(node, pr=pr)
    counts = found.counts
    if found.verdict != kind or found.entries or any(counts.values()) or opened_by(pr, node):
        return None
    if kind == "clean" and found.listed:
        return None
    if open_threads((pr.get("reviewThreads") or {}).get("nodes") or []):
        return None
    return found.verdict_heading, found.headline


def qodo_comment(pr: Node) -> Node | None:
    """Qodo's newest findings comment, told from its summary comment by the vocabulary's heading."""
    heading = adapter.VOCABULARIES["qodo"]["comment_heading"]
    comments = [
        c for c in reviewer_nodes(pr, "comments", QODO_LOGIN) if heading.search(c.get("body") or "")
    ]
    return max(comments, key=lambda c: c.get("createdAt") or "", default=None)


def qodo_comments_blind(pr: Node) -> bool:
    """True where Qodo's findings comment can sit behind the comments window unseen."""
    if window_blind(pr, "comments", QODO_LOGIN):
        return True
    return (
        page_flag(pr, "comments", "hasPreviousPage")
        and bool(reviewer_nodes(pr, "comments", QODO_LOGIN))
        and not qodo_comment(pr)
    )


def collected(
    pr: Node, login: str, kind: str
) -> tuple[list[tuple[str, adapter.Section, str]], str]:
    """Each section of `kind` in this login's rounds, where it was raised, its round, and the field.

    Every round rather than the head's, since an unanswered finding survives a push. The field
    reads `N (on_head=X earlier=Y)`. A tally
    holding a count the reader cannot believe reads `?`.
    """
    head = pr["headRefOid"]
    found = []
    for node in reviewer_nodes(pr, "reviews", login):
        oid = commit_oid(node) or ""
        where = (
            "commit unknown, treat as outstanding"
            if not oid
            else "on head"
            if oid == head
            else f"raised on {oid[:8]}, earlier round"
        )
        rid = node.get("id") or oid
        found += [(where, s, rid) for s in reading(node, login, pr).sections if s.kind == kind]

    def tally(on: bool | None) -> str:
        n = adapter.total(s.findings for w, s, _ in found if on is None or (w == "on head") == on)
        return "?" if n is None else str(n)

    return found, f"{tally(None)} (on_head={tally(True)} earlier={tally(False)})"


def describe(thread: Node) -> str:
    """One line naming a thread by what a reader recognizes it as, never by its id."""
    login = (first_comment(thread).get("author") or {}).get("login")
    words = thread_words(thread)[:120]
    return f"{thread.get('path')}:{thread.get('line')} by {login}: {words}"


_TYPOGRAPHIC_FOLD = str.maketrans(
    {
        "\u2018": "'",  # left single quotation mark
        "\u2019": "'",  # right single quotation mark
        "\u201c": '"',  # left double quotation mark
        "\u201d": '"',  # right double quotation mark
        "\u2013": "-",  # en dash
        "\u2014": "-",  # em dash
        "\u2026": "...",  # horizontal ellipsis
    }
)


def matching_threads(threads: list[Node], match: str, path: str | None) -> list[Node]:
    """Threads whose finding text contains `match`, narrowed by `path` where one is given.

    Matched on the finding's words rather than a line number, which a fix push moves.
    Case-insensitive. Both sides fold typographic characters through `_TYPOGRAPHIC_FOLD` and
    whitespace to a single space. The raw comment and the words `describe()` prints are each
    compared, so a pattern copied from either selects its thread. Every thread either form selects
    is returned, since preferring one form could answer the wrong thread.
    """
    needle = fold_finding(match)
    at_path = [t for t in threads if path is None or t.get("path") == path]
    return [
        t for t in at_path if needle in finding_text(t) or needle in fold_finding(thread_words(t))
    ]


def fold_finding(text: str) -> str:
    """The form `--match` compares in, as `matching_threads` describes."""
    return " ".join(text.split()).translate(_TYPOGRAPHIC_FOLD).lower()


def finding_text(thread: Node) -> str:
    """A thread's opening comment in the form `--match` compares against."""
    return fold_finding(first_comment(thread).get("body") or "")


def attested(pr: Node) -> bool:
    """Whether an attestation vouches for this pull request's head, per `attestation`."""
    return attestation(pr) is not None


def attestation(pr: Node) -> str | None:
    """The findings count an owner's, member's, or collaborator's attestation of this head carries.

    None where no attestation vouches for the head against the pull request's current base, and
    "unknown" where the pass recorded no count.

    Read over every comment not hidden, with the author association keeping a passer-by's marker
    from vouching. The marker counts only as a line of its own outside a fence.
    """
    head, base = pr.get("headRefOid") or "", pr.get("baseRefName") or ""
    for _, lines in trusted_comments(pr):
        for line in lines:
            m = ATTESTATION.fullmatch(line)
            if m and m.group(1) == head and m.group(2) == base:
                return m.group(3)
    return None


def promotion(pr: Node) -> bool:
    """Whether this head is owed a Copilot round, which limits a local pass to `head_tables_yield`.

    Without a review policy on the payload that is a merge into the default branch, the behavior
    before `pr_review_policy` existed. With one, it is a base the policy's gated Copilot entry covers,
    while a further round is allowed or one already covers the head. So a repository capping its
    rounds falls back to an attested local pass once the cap is spent. An unread default branch
    still demands the round, since nothing proves the base is not the default.
    """
    default, bot = default_branch(pr), bot_entry(pr, "copilot")
    if not default or bot is None:
        return not default or pr.get("baseRefName") == default
    if not bot.gate or not bot.covers(pr.get("baseRefName") or "", default):
        return False
    return reviewed_head(pr) or bot.rounds_left(reviewed_heads(pr), reviews_truncated(pr))


def reviewed_oids(nodes: list[Node]) -> set[str]:
    """The distinct commits these reviews cover, a refusal or a review naming no commit excluded."""
    return {oid for n in nodes if not refusal_of(n) and (oid := commit_oid(n))}


def reviewed_heads(pr: Node, login: str = REVIEWER) -> int:
    """The distinct heads reviewer `login`'s own reviews cover on this pull request, refusals excluded."""
    return len(reviewed_oids(reviewer_nodes(pr, "reviews", login)))


def copilot_settled(pr: Node) -> bool:
    """Whether no Copilot round can settle this head: Copilot off, ungated, or its cap spent or uncounted."""
    bot = bot_entry(pr, "copilot")
    spent = bot is not None and not bot.rounds_left(reviewed_heads(pr), reviews_truncated(pr))
    return bot is not None and (bot.never_waited_on() or spent)


def holds(pr: Node) -> bool:
    """Whether a local pass rather than a Copilot round is to cover this head, attested or not."""
    return not promotion(pr) and (
        copilot_settled(pr)
        or not (reviewer_requested(pr) or reviews_truncated(pr) or partial_on_record(pr))
    )


def polled_past(pr: Node, ignore_quota: bool, request: bool) -> bool:
    """Whether `wait` reads on past a head refusal its body-less liveness read took for a round.

    Only a head no Copilot round covers is read past, and `--ignore-quota-signal` reads past any.
    An excluded-files one, or any `copilot_settled` waives, is held for a local pass, or read past
    while a request is pending.
    """
    refusal = refusing_review(pr)
    if refusal is None or reviewed_head(pr):
        return False
    waived = excluded_refusal(refusal) or copilot_settled(pr)
    return ignore_quota or (waived and (reviewer_requested(pr) or (not request and holds(pr))))


def head_tables_yield(pr: Node, gone: frozenset[str] = frozenset()) -> bool:
    """Whether a round covers the head and no table there keeps a local pass from covering it.

    No head round carries a table. Or the newest one names the changed files and notes a row.
    """
    head = head_reviews(pr)
    node = newest_of([n for n in head if reading(n).table is not None])
    changed, cut = changed_paths(pr)
    if node is None or cut or files_unread(pr):
        return bool(head) and node is None
    fit = tables.fit(reading(node), (pr.get("files") or {}).get("nodes") or [], changed, gone)
    return bool(fit.noted) and fit.same_files


def local_cover(pr: Node, gone: frozenset[str] = frozenset()) -> bool:
    """Whether a recorded local pass stands in for a Copilot round on this head.

    It stands in only where all of these hold:

    - The review policy owes the head no Copilot round, by default off the default branch. Where it
      owes one, `head_tables_yield`, since a clean file table stays first.
    - The head is one its writer attests.
    - No round on record read part of a diff, and the whole review history is in view.

    A refusal on this head is Copilot's own word, which only a later Copilot round on the head
    spends. One saying every changed file is in Copilot's default exclusions is the exception,
    since no round will follow it. A refusal on an earlier head is spent by the head moving. Where
    `copilot_settled` holds on a head owed no round, none is coming, so the first two alone apply.
    """
    owed = promotion(pr)
    if not attested(pr) or (owed and not head_tables_yield(pr, gone)):
        return False
    refusal = refusing_review(pr)
    return (copilot_settled(pr) and not owed) or (
        (refusal is None or excluded_refusal(refusal))
        and not (reviews_truncated(pr) or partial_on_record(pr))
    )
