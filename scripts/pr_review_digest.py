"""The review gate's digest, rendered off one payload, for the gate in `pr_review.py`.

This is a library module and has no command line. `pr_review.py` imports it as a sibling, and
`pr_review.digest` does the reads: the payload, the normalized checks, and the run log behind a
refusal.
`render` takes those results as arguments and makes no call. The header is an ordered list of
fields, so a new one is one entry. The fixed advisory lines are an ordered table, one row each.
"""

from __future__ import annotations

from datetime import datetime

import pr_review_answers as answers
import pr_review_copilot as adapter
from pr_review_check_lines import check_lines
from pr_review_checks import checks_stuck, checks_tally
from pr_review_payload import covering_bot
from pr_review_promotion import coverage
from pr_review_rounds import (
    CODERABBIT_LOGIN,
    KNOWN_REVIEWERS,
    OTHER_REVIEWERS,
    QODO_LOGIN,
    REVIEWER,
    answered_outside_review,
    collected,
    excluded_refusal,
    first_comment,
    head_nodes,
    head_reviews,
    is_open,
    newest_of,
    open_threads,
    opened_by,
    possible_quota,
    qodo_comment,
    qodo_comments_blind,
    quota_refusal,
    rate_limited_by,
    reading,
    refusing_review,
    review_effort,
    reviewer_nodes,
    reviewer_requested,
    shape_hold,
    stopping_refusal,
    thread_author,
    threads_truncated,
    uncounted_verdict,
    window_blind,
)
from pr_review_summary import rabbit_on_head, summary_blind
from pr_review_title import title_field, title_lines

NO_THREAD, NOTED = answers.NO_THREAD, answers.NOTED
BEHIND_THE_WINDOW = (
    "  BEHIND THE WINDOW ({value}): the newest {window} carry "
    "none from the reviewer and older ones exist, so this cannot decide"
)
THREADS_TRUNCATED = (
    "  THREADS TRUNCATED: this pull request carries more review threads than the "
    "100 read here, and the connection reads oldest-first, so the ones cut off are "
    "the newest rather than the oldest, exactly the ones most likely to still be "
    "open. `threads=` and `unresolved=` above undercount. Read the rest with "
    "`reply`'s own paginated walk before trusting either number"
)


def digest_refusal(pr: dict) -> dict | None:
    """The refusal the digest reports: a stopping one, else one standing in for a missing head round."""
    return stopping_refusal(pr) or (None if head_reviews(pr) else refusing_review(pr))


def run_log_reading(state: str, line: str) -> str:
    """The digest line naming the reading `transient_state` gave, empty where it gave none."""
    readings = {
        "owed": "transient. The run log names a fetch failure, not a rate limit, so one "
        "re-request is owed",
        "pending": "transient. The one re-request it is owed is pending",
        "sent": "possible quota. The one re-request it was owed was sent and nothing answered it",
        "spent": "possible quota. The run log names a fetch failure, but the round before was "
        "an error refusal too",
    }
    return f"  RUN LOG READING: {readings[state]}: {line}" if state else ""


def state_fields(pr: dict) -> list[tuple[str, object]]:
    """`state=` and when it changed, where the pull request is no longer open, else nothing."""
    if is_open(pr):
        return []
    merged, commit = pr.get("mergedAt"), (pr.get("mergeCommit") or {}).get("oid")
    stamp = ("merged_at", merged) if merged else ("closed_at", pr.get("closedAt"))
    return [("state", pr["state"]), stamp, ("merge_commit", commit[:8] if commit else None)]


def one_line(line: str) -> str:
    """`line`, or past its indent on one line, so an API string's break opens no `status=` line."""
    indent = line[: len(line) - len(line.lstrip(" "))]
    return line if line.splitlines() == [line] else indent + " ".join(line.split())


def header(fields: list[tuple[str, object]]) -> str:
    """Join each `key=value` pair by one space, leaving out a field whose value is None."""
    return " ".join(f"{key}={value}" for key, value in fields if value is not None)


def render(
    owner: str,
    repo: str,
    num: int,
    pr: dict,
    checks: list[dict],
    now: datetime,
    grace: float,
    stall: float,
    quota: str,
    run_log: str,
    seen: set[str] | None,
    hub: str,
    window: int,
    fields_out: list[tuple[str, object]] | None = None,
) -> tuple[str, int]:
    """Render the digest and return it with the unresolved count.

    `quota` is the run log's rate-limit sentence for the refusal `digest_refusal` names, read by the
    caller. `run_log` is the caller's `RUN LOG READING` line for that refusal, empty for none.
    Where `seen` is a set, only threads absent from it print, marked new, and are added.
    Where `fields_out` is a list, the header's fields and the counts a gate reads are appended.
    """
    head = pr["headRefOid"]
    revs = reviewer_nodes(pr, "reviews")
    on_head = head_reviews(pr)
    newest = newest_of(on_head)
    found = reading(newest, pr=pr) if newest is not None else None
    effort, effort_source = review_effort(pr)
    cover, cover_why = coverage(pr)
    hold = shape_hold(pr)
    notes = answers.noted(pr)
    acks = answers.acknowledged(pr)
    threads = pr["reviewThreads"]["nodes"]
    truncated = threads_truncated(pr)
    unresolved = open_threads(threads)
    by_login = {
        login: sum(1 for t in unresolved if thread_author(t) == login) for login in KNOWN_REVIEWERS
    }
    by_login["other"] = sum(1 for t in unresolved if thread_author(t) not in KNOWN_REVIEWERS)
    contributors = {login: n for login, n in by_login.items() if n}
    breakdown = (
        " (" + " ".join(f"{login}={n}" for login, n in contributors.items()) + ")"
        if len(contributors) > 1 or "other" in contributors
        else ""
    )
    missed, missed_field = collected(pr, REVIEWER, "previously_missed")
    outside, outside_field = collected(pr, CODERABBIT_LOGIN, "previously_missed")
    listed = len(opened_by(pr, newest)) if newest is not None else 0
    flagged = uncounted_verdict(pr)
    advisory = uncounted_verdict(pr, "clean")
    answer = answered_outside_review(pr)
    refusal = digest_refusal(pr)
    refusal_field = (
        "no"
        if not refusal
        else "QUOTA"
        if quota_refusal(refusal) or quota
        else "ERROR"
        if possible_quota(refusal)
        else "EXCLUDED"
        if excluded_refusal(refusal)
        else "YES"
    )
    blind = "comments" if window_blind(pr, "comments") else ""
    answered = "yes" if answer else ("unknown" if blind else "no")
    ok, total = checks_tally(checks)
    stuck = checks_stuck(checks, now, grace, stall)
    other_on_head = [
        login
        for login in OTHER_REVIEWERS
        if (
            rabbit_on_head(pr)
            if login == CODERABBIT_LOGIN
            else head_nodes(pr, reviewer_nodes(pr, "reviews", login))
        )
    ]
    covered = covering_bot(pr, "coderabbit") is not None
    unread = covered and summary_blind(pr) and CODERABBIT_LOGIN not in other_on_head
    other_limited = {
        login: name for login in OTHER_REVIEWERS if (name := rate_limited_by(pr, login)) is not None
    }
    qodo = qodo_comment(pr)
    qodo_open = [s for s in reading(qodo, QODO_LOGIN).sections if s.kind == "open"] if qodo else []
    shown = [t for t in unresolved if seen is None or t["id"] not in seen]
    if seen is not None:
        seen.update(t["id"] for t in shown)
    plus = "+" if truncated else ""
    # The repository leads the line, since a digest of the wrong pull request is well-formed.
    fields: list[tuple[str, object]] = [
        ("repo", f"{owner}/{repo}"),
        ("pr", num),
        *state_fields(pr),
        ("head", head[:8]),
        ("rounds", len(revs)),
        ("review_on_head", "yes" if on_head else "local" if cover == "local" else "NO"),
        ("other_reviewed", ",".join(other_on_head) or None),
        ("other_unknown", CODERABBIT_LOGIN if unread else None),
        (
            "other_rate_limited",
            ",".join(f"{login}:{name}" if name else login for login, name in other_limited.items())
            or None,
        ),
        ("effort", effort),
        ("effort_source", effort_source),
        ("coverage", cover.upper() if cover in ("partial", "unknown") else cover),
        (
            "shapes",
            ("ACKNOWLEDGED" if hold[2] else "HELD") if hold else "NOTED" if notes else "ok",
        ),
        ("title", title_field(pr)),
        ("refusal", refusal_field),
        ("threads", f"{len(threads)}{plus}"),
        ("unresolved", f"{len(unresolved)}{plus}{breakdown}"),
        ("suppressed", collected(pr, REVIEWER, "suppressed")[1]),
        ("previously_missed", missed_field if missed else None),
        (
            "overview",
            f"{'?' if found.open is None else found.open}/{listed}"
            if found is not None and found.marked
            else None,
        ),
        ("cr_outside_diff", outside_field if outside else None),
        ("qodo_open", len(qodo_open) if qodo else "unknown" if qodo_comments_blind(pr) else None),
        ("answered_outside_review", answered),
        ("requested", "yes" if reviewer_requested(pr) else "no"),
        ("merge", str(pr.get("mergeStateStatus"))),
        ("checks", f"{ok}/{total}"),
        ("stuck", ",".join(sorted({s for _, s in stuck})) or None),
        ("new", len(shown) if seen is not None else None),
    ]
    owed, marked = answers.owed(pr)
    keyed = {it.kind: answers.mark(it, acks) for it in answers.items(pr)}
    if fields_out is not None:
        fields_out += [*fields, (NO_THREAD, owed), (NOTED, len(notes))]
    lines = [header(fields)]
    if refusal:
        lines.append(
            "  COPILOT REFUSED THIS ROUND: the newest Copilot review on this pull request says "
            "it did not review, so it covers nothing. The body below says which remedy applies, "
            "and any run log line under it says whether a re-request is owed"
        )
        lines += [
            f"    {ln.rstrip()}" for ln in (refusal.get("body") or "").splitlines() if ln.strip()
        ]
        if quota:
            lines.append(f"  RATE LIMIT FROM THE REVIEWER'S RUN LOG: {quota}")
        if run_log:
            lines.append(run_log)
    if notes:
        cut = sum(n.text.split(": ", 1)[-1].startswith(adapter.CUT_SHORT) for n in notes)
        said = (
            "the reader placed part of what the reviewer sent nowhere, so read the body itself "
            "before closing the review loop. A spelling to add belongs in `scripts/reviewers/` "
            f"on {hub}, which hosts this script"
            if cut < len(notes)
            else ""
        )
        if cut:
            said += (". A" if said else "a") + (
                " skipped-files list names only some of the files the reviewer skipped, and no "
                "reason for the rest reaches this reader. Find them among the pull request's "
                "changed files the list does not name, and answer each such note with "
                f"`comment {num} --repo {owner}/{repo} --ack <key>=<outcome> --body <outcomes>`"
            )
        lines.append(f"  {NOTED} ({len(notes)}): {said}")
        lines += [
            f"    {note.text}" + (f" ({m.strip()})" if (m := answers.mark(note, acks)) else "")
            for note in notes
        ]
    if hold:
        lines.append(
            f"  UNPLACED ON THE HEAD (fingerprint={hold[0]}): a round covering the head carries "
            + (
                "parts an owner, member, or collaborator acknowledged with written outcomes"
                if hold[2]
                else "text the reader cannot place, where a finding can sit. Read each part whole "
                "in the review body, the excerpt only locating it, and give each item an outcome, "
                "fixed with its SHA, declined with evidence, or recorded under `pr-review-conduct` "
                f"outcome 4. Post them with `comment {num} --repo {owner}/{repo} --fingerprint "
                f"{hold[0]} --body <outcomes>`"
            )
        )
        for part in hold[1]:
            lines += [f"    {part.note}", *([] if hold[2] else adapter.excerpt(part.text))]
    lines += title_lines(pr)
    if owed:
        lines.append(
            f"  {NO_THREAD} ({owed}){keyed.get(NO_THREAD, '')}: the round covering the head names more findings "
            "than its open entries link to threads on this pull request, or lists one no thread "
            f"sits on, so {owed} {'is' if owed == 1 else 'are'} raised where polling "
            "threads cannot see them. Read the review body and give each the triage a suppressed "
            "finding gets. A thread past the hundred read here counts too, and `threads=` "
            "carries a trailing `+` where that page was cut"
            + (". Each findings list item prints below" if marked else "")
        )
        lines += marked
    if flagged and found is not None and found.listed:
        lines.append(
            f"  VERDICT WITH NO COUNTED FINDING{keyed.get(answers.VERDICT, '')}: the round covering the head opens on "
            f"`{flagged[0]}` and states no open finding, so its headline and its findings list "
            "or file table are where what it flags is named. Give both the triage a suppressed "
            "finding gets"
        )
    elif flagged:
        lines.append(
            f"  VERDICT WITH NO COUNTED FINDING{keyed.get(answers.VERDICT, '')}: the round covering the head opens on "
            f"`{flagged[0]}` and counts no finding, so its headline is the one place what it "
            "flags is named. Give the headline the triage a suppressed finding gets"
        )
    if flagged:
        lines.append(f"    {flagged[1] or '(the headline carries no prose)'}")
    if advisory and advisory[1]:
        lines.append(
            f"  CLEAN VERDICT HEADLINE: the round covering the head opens on `{advisory[0]}` and "
            "counts no finding. Its headline may name a remaining nit, new or already answered, "
            "which nothing here tells apart, so this is advisory and changes no exit code"
        )
        lines.append(f"    {advisory[1]}")
    if cover in ("table", "carried:table", "local", "dependabot", "partial", "unknown"):
        lines.append(f"  COVERAGE IS {cover.upper()}: {cover_why}")
    elif cover == "none" and on_head:
        lines.append(
            "  NO COVERAGE IS SHOWN: no round covering the head states coverage, and "
            f"{cover_why or 'nothing stands in'}. Merge Gate item 2 reads this field"
        )
    lines.extend(check_lines(pr, checks, stuck, now))
    for value, template in (
        (blind, BEHIND_THE_WINDOW),
        (truncated, THREADS_TRUNCATED),
    ):
        if value:
            lines.append(template.format(value=value, window=window))
    if answer:
        # Printed whole, since its wording is the only thing separating a refusal from a remark.
        lines.append(
            f"  COPILOT COMMENT ({answer.get('createdAt')}, newer than any review): "
            "the reviewer answered without reviewing, so read the body below and "
            "decide, since a refusal is terminal and a remark is not"
        )
        lines += [
            f"    {ln.rstrip()}" for ln in (answer.get("body") or "").splitlines() if ln.strip()
        ]
    mark = "NEW " if seen is not None else ""
    for t in shown:
        c = first_comment(t)
        body = " ".join((c.get("body") or "").split())
        lines.append(f"  {mark}{t['id']} {c.get('path')}:{c.get('line')} {body[:160]}")
    # Printed whole, since a finding with no thread appears nowhere but here.
    lines += answers.unthreaded_lines(pr, owner, repo, num)
    return "\n".join(map(one_line, lines)), len(unresolved)
