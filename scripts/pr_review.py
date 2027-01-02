#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2"]
# ///
"""Consolidated Copilot-review status for a PR - one command, one compact digest.

Why this exists: 4,513 of the measured `gh` invocations were one call per agent turn, and
each turn re-bills the whole session context. The bytes `gh` returns are trivial, averaging
574, so the round-trips are the entire cost. This collapses a poll cycle into a single
invocation whose output is a few hundred bytes. See GOVERNANCE.md "Context and Delegation
Discipline" for the rule this implements.

This file is the gate: the plumbing, the wait loop, and the writes. The head's checks
are read by `pr_review_checks.py` and its review rounds by `pr_review_rounds.py`, both off a payload
this file fetched. `pr_review_digest.py` renders the digest from those readings.
`pr_review_answers.py` holds the verdict's exit and the acknowledgment record. What a reviewer's
body says is read by `pr_review_copilot.py`, whose vocabulary lives in
`reviewers/<name>.json`. A change in the reviewer's wording is therefore a data edit there and
never an edit here. A part of a head round the adapter cannot place holds the gate. A trusted author's
written outcomes acknowledge it, and on an earlier round it is a note.

Subcommands
  attest   Publish that a recorded local pass covers the pull request's head, as a comment carrying
           `<!-- fleet-local-review: head=<sha> base=<branch> findings=<n> -->` that `status` and
           `wait` read. An attestation counts only against the base it names. It reads the
           receipt `local_review.py` keeps in the checkout's git directory. It refuses unless all
           of these hold:
           - The checkout (--checkout, default the current directory) is at the pull request's
             head with no change beyond it.
           - The checkout's merge base with the base branch is the pull request's own.
           - `local_review.py status` reports a covering pass against the base.
           Exit 0 = posted. 64 = the write scope could not be established or excludes the target.
           65 = the pull request could not be read. 66 = the response did not confirm the comment.
           67 = the checkout is not the head, holds changes, or measures another merge base, or that
           merge base could not be read. 68 = no current local pass covers the content.
  comment  Post one PR-conversation answer, including a suppressed-finding disposition. The PR
           node id is read in the same run, and the returned comment URL and body confirm the
           write. Exit 0 = done. 64 = write scope could not be established or excludes the
           target. 65 = the PR could not be read. 66 = the response did not confirm the comment.
           --fingerprint posts the body as the acknowledgment of the unplaced set `status` names,
           with `<!-- fleet-shape-ack: fingerprint=<fp> -->` beneath it. --ack KEY=OUTCOME, once
           per item, posts it as the answer to the item `status` prints that key beside. Such an
           item is a finding no thread carries, a noted part, or a verdict naming no counted
           finding. Each pair adds `<!-- fleet-finding-ack: key=<key> outcome=<outcome> -->`.
           `pr_review_answers.py` holds the outcomes each item takes. 69 = an --ack names a key
           no such item carries or an outcome that item does not take. It is also an --ack or
           --fingerprint body with no prose outside code.
  claims   Check the description against the branch it describes. A body claiming a commit or
           quoting a `uses:` ref the head tree no longer carries is a silent failure. It is caught
           by a reviewer or not at all. Read-only. Exit 0 = every reference resolves. 70 = one does
           not. 71 = there were references and none could be read, so nothing was decided.
  cleanup  Forwarded to `pr_cleanup.py`, which holds the contract and the exit codes. A command
           line naming this script therefore keeps working under the allow rule the host-safety
           installer registers for it.
  merge    Forwarded to `pr_merge.py`, which holds the contract and the exit codes, for the same
           reason. It squash-merges a pull request into `develop` only where the Merge Gate's
           mechanically readable items read met. The items no code here reads stay the driver's
           per `pr-review-conduct`'s Merge Gate.
           A run that may merge ends on one `next=` line naming the route its status lines
           decide. With `--open-promotions` it only reads, and prints none.
  status   One digest line, any unresolved threads, any late reply in a resolved thread, and any
           finding no thread carries. Read-only.
           Exit 0 = no Copilot review covers the head yet. 0 is also the exit where the review
           covering the head states no partial coverage and its verdict counts what it flags. 42 = the
           round covering the head states it read fewer files than the pull request changed. 42 is
           also the exit where the round covering the head states nothing it can believe while an
           earlier round on record states partial coverage. 50 = that round opens on a verdict
           other than the clean one, while all of these hold:
           - It states no open finding and has no open entry.
           - It opens no thread.
           - It collapses no suppressed or previously-missed finding.
           - No thread is open.
           What it flags is then named in its headline, printed under
           `VERDICT WITH NO COUNTED FINDING`, and in any findings list or file table the body
           carries. A trusted `comment --ack` answering the key printed there clears it, though
           never as `fixed`, since a fix moves the head. A clean verdict on the same terms prints its headline under `CLEAN VERDICT
           HEADLINE`, which changes no exit code. A clean round whose findings list or file
           table names a finding prints none, since `FINDINGS WITH NO THREAD` names those.
           50 is also a head round's part the adapter cannot place, `shapes=HELD` with an
           excerpt under `UNPLACED ON THE HEAD`. A trusted comment acknowledging its
           fingerprint clears it, `shapes=ACKNOWLEDGED`. 50 is also a held title, `title=HELD` with
           each fix under `TITLE NOT CONVENTIONAL`. It is over 72 characters, ends in a period, or
           holds a capitalized bind word inside it. It exits 50 where a Copilot round covers the
           head and its coverage does not read partial. A retitle clears it, and `merge` refuses
           it on any head. Dependabot's reads `title=exempt`. 50 is also a promotion whose body
           lacks a closing keyword for an issue its range's `Closes on promotion:` lines name, or
           whose range is unread, or a head into the default branch not shown to be no promotion, on
           any head, as `pr_review_closing.py` states. 50 is also an entry under a findings heading in
           the body that references no issue, on any open head, as `pr_review_findings.py` states.
           `coverage=` names how the head's diff is shown read: `full` or `PARTIAL` as the round
           states it, `UNKNOWN` for a statement this cannot believe or a body it failed on (`PARTIAL`
           beside an earlier partial round), `table` where a round covering the head names exactly
           the changed files in its own table, one added, modified, renamed, or deleted with no
           changed line GitHub counts left out where unnamed, `carried:table` where the newest round
           carrying a table does, `local` where an attested local pass covers a head the review
           policy hands to one, by default off the default, or a head owed a Copilot round that one
           covers, none stating coverage or carrying a table and no table standing in, or a
           promotion whose head table omits only files each read on the develop pull request last
           changing it, `dependabot` where only green Dependabot bumps changed a promotion's files
           or a table names the rest, and `none` otherwise. A table with a row for a changed file that
           is noted as possibly not reviewed, or says nothing readable, stands in for nothing, and the
           reason names those rows. An attested local pass covers such a head. On a head owed a Copilot
           round carrying its own table, the newest one has to name exactly the changed files. A table stands in only where no round on
           record states partial coverage and the whole review history is in view. `none` decides
           no exit code and prints a note, since pr-review-conduct's Merge Gate item 2 reads it.
           A promotion re-reviews content its feature pull requests already carried, so the hosted
           review runs once per change, at the promotion. On a pull request into any other branch
           the attested local pass covers every head, `review_on_head=local` where no Copilot round covers it.
           `review_on_head` and `rounds=` name Copilot's own coverage, never "no review of any
           kind covers this head". `other_reviewed` names a tracked other reviewer that posted on
           the head, identity and commit only, or CodeRabbit where its summary records a clean
           pass on the head. A review's empty body there is its own "reviewed, nothing to flag"
           shape, not a gap. `other_unknown` names CodeRabbit where the policy covers it on this
           base and neither a review on the head nor any summary of its is in view, while older
           comments sit behind the window. So its summary may be unread rather than absent.
           `other_rate_limited` names one whose newest comment or review is its own rate-limit
           notice. `refusal=` reads the newest Copilot review where it is a refusal: `QUOTA` for
           the account quota or an error whose run log names a rate limit, `ERROR` for any other
           error refusal, `EXCLUDED` for one saying every changed file is in Copilot's default
           review exclusions, `YES` for any other refusal. Under `ERROR`, a `RUN LOG READING` line
           names the reading taken. It is transient where the run log names a fetch failure while
           the refusal's one re-request is still `owed` or `pending`. It is possible quota once
           that re-request is `sent` with no round answering it. A second error refusal in a
           row, `spent`, reads possible quota too. Both hold although the log still names a fetch
           failure. Else it is possible quota. `status` exits 0 over a refusal, `wait` 41.
           `unresolved` counts every open thread whoever opened it, its breakdown attributing the
           known logins. Both `threads=` and `unresolved=` read one 100-thread page, a trailing
           `+` and a `THREADS TRUNCATED` block naming a cut page. `suppressed=`,
           `previously_missed=`, and `cr_outside_diff=N (on_head=X earlier=Y)` count findings
           collapsed into review bodies over every round, split into the head's and earlier ones,
           each printed whole with its acknowledgment key since no thread its reviewer opened carries it. A tally holding a count the reader cannot believe reads `?`. `qodo_open=N`
           counts Qodo's findings comment entries with no Resolved or Dismissed badge, `unknown`
           where that comment can sit behind the window. `overview=T/M` is the open findings the
           round covering the head states beside the threads that round opened, `?` where it
           states no count. A count it cannot believe reads `?` too. `FINDINGS WITH NO THREAD`
           counts the round's findings with no thread and marks each listed item, as
           `scripts/README.md` defines. Each of these is owed the triage a suppressed finding
           gets, and none decides an exit code. `merge` refuses until a `comment --ack` answers
           each, and each noted part, by the `key=` printed beside it. On a pull request no longer open, `pr=` is
           followed by `state=` with `merged_at=` and `merge_commit=`, or with `closed_at=`. Its `merge=UNKNOWN` never clears.
           A resolved thread whose newest comment is another author's, who did not resolve it,
           prints under `LATE REPLIES` with that comment's link. `pr_review_resolved.py` states the
           reading. `wait` and `merge` print it too, and it decides no exit code.
           An open pull request whose target moved after its head's checks ran prints `note: BASE_MOVED`, as `pr_review_base.py` states. It decides no exit code.
  reply    Answer one thread selected by its text, and resolve it on request. Exists
           because the hand-run form keeps failing the same way. The failure is a node id typed
           into a mutation. Such an id resolves globally and so writes to a real thread somewhere
           rather than failing. This takes a pull request number and words from the
           finding, queries the id itself, and offers no argument an id fits in. A finding
           posted twice on one file, threads whose opening comments read the same, is
           answered as one under --all-identical. --late-reply matches the words against the
           threads `status` names under `LATE REPLIES` in place of the unresolved ones, and takes
           no --resolve. Exit 0 = done. 60 = no thread matched.
           61 = more than one did and the flag did not apply. 62 = the reply returned no url or
           an empty body, so this run did not resolve its thread. 63 = the resolve did not report the
           thread resolved. 64 = the write scope could not be established or excludes the target.
  wait     Request a review where none is outstanding, then poll until Copilot's review lands on the
           current head, then print the digest. The auto-request is skipped:
           - Once a review past --min-rounds covers the head.
           - Once Copilot has answered outside a formal review.
           - Once one is pending.
           - Under a refusal or quota reading below, since a request into a reached limit spends
             quota and returns the same refusal.
           An error refusal whose run log names a transient fetch failure is owed one re-request, unless the round before it was
           an error refusal too. A re-request already made after the refusal is never sent again.
           A held head names it under COPILOT_ERROR_TRANSIENT instead. The auto-request is also skipped on a pull
           request the review policy hands to an attested local pass, by default one into a
           branch other than the default. There an attested head has its checks polled instead while they can still
           move its merge and no thread is open on it, and one with no attestation exits 49. --request asks for a round anyway.
           The review policy can hold the Copilot request until the head's checks pass. An explicit CodeRabbit or Qodo
           is asked by a PR conversation comment once per head. An after-checks one is asked only on green checks,
           awaited within --timeout after a poll for a Copilot round, and read once by any other wait, a held one's too.
           The bot id is read from the repository's most recently updated pull requests, the last
           HISTORY_PRS, widened once to HISTORY_PRS_WIDE. Nothing is requested where neither carries any Copilot
           activity. The loop runs in-process, so a 45-minute wait costs one agent turn, not 90. A pull request
           found no longer open, on the first read or on any poll, is neither requested nor polled further. `wait` then prints its digest and exits
           as `status` does, so a 0 there says nothing about review coverage, and `state=` says why.
           No poll sleeps past --timeout. The digest prints after the reads that follow it. A SIGINT or SIGTERM prints one line naming it and re-raises that signal, exiting 130 on Windows instead.
           Every exit printing the digest also prints a held title's and a promotion's closing-set status lines, which leave a non-zero code as it is.
           Exit 0 = review present, or on a held head an attested local pass whose checks no longer
           hold the poll, with no thread open where the pull request is open. Exit 0 on a review
           present polls the checks only for an after-checks CodeRabbit or Qodo still to ask, so it does not prove the required checks ran. On an open attested held head that the payload's commits include,
           every workflow run the read reaches on that head has then completed. The read reaches the
           head's last 50 check suites and those of its first CHECKS_WINDOW rollup contexts. A
           CLEAN, UNSTABLE, or HAS_HOOKS merge owes no required check. Under any other merge, an
           open attested held head nothing holds exits 45 where its rollup was unreadable. So does
           a DIRTY one where no check this can read has posted. A DIRTY or BEHIND one also exits 45
           where a required check is unregistered or from another app. Exit 0 can then leave a
           required check unregistered only under unread rules, a `CHECKS TRUNCATED` rollup, a
           DRAFT merge, or a pull request not open.
           30 = still pending at the timeout. On a held head it is any hold
           `status=CHECKS_PENDING` names, a required check still settling, a workflow run still
           open, and a CodeRabbit or Qodo check not yet passed or failed on any merge state among
           them, the last unless that reviewer's newest output is a rate limit since it began.
           Where the rollup holds a type this cannot read, a BLOCKED hold's note says an unmet
           required check may sit in its unread part. It is also a round past --min-rounds not
           yet landed. It is also checks the review policy waits on still running, `status=CHECKS_BEFORE_REVIEW`.
           40 = no Copilot review covers the head, in any of these cases:
           - The reviewer answered outside a formal review.
           - The request returned success and recorded nothing on the pull request.
           - The reviewer writes under a login no query filters on.
           - The review policy held the request until the checks pass, and they failed.
           41 = the newest round is a refusal or a quota state. The kind is printed in its status
           line and, for a refusal on this pull request, in the digest's `refusal=`. The cases are:
           - A refusal on the head. One saying every changed file is in Copilot's default review
             exclusions is one only where no local pass is to cover the head, its status line
             `REVIEW_EXCLUDED_FILES_ONLY`.
           - The pull request's newest review being a quota or error refusal on any head. Where the
             policy hands heads to a local pass, by default off the default branch, an attested pass
             on a later head covers that head instead, as it covers any head no Copilot round settles.
           - The reviewer's newest activity elsewhere in the repository being a quota refusal
             nothing answered since while this head carries none of its own.
           Proceed on the other reviewers' coverage rather than retrying, and pass
           --ignore-quota-signal once the quota is believed to have reset. A transient error
           refusal whose one re-request is pending exits 30 instead. 42 and 50 = the review landed
           and `status`'s readings apply to it. 44 = the review loop closed, the merge reads BLOCKED, and a required check
           is in a shape no wait clears. It is queued with nothing acting on it, expected and
           never posted, running far past the job's cost, held by its environment, still in
           progress inside a run that has completed, or failed. On a held head a check running
           long or held by its environment polls to 30 instead. 44 also covers, before any review, checks the review
           policy holds a request for: one in a shape no wait clears, none posted on a DIRTY head, or one unreadable.
           45 = an open attested held head that nothing holds, its merge other than CLEAN,
           UNSTABLE, or HAS_HOOKS. One case is a payload with no commit matching the head, named
           `CHECKS UNREADABLE` in the digest. Another is a DIRTY merge with no check posted that
           this can read. The last is a DIRTY or BEHIND merge where a check the base branch's
           rules require has not registered, or came from another app. That last needs the rules read and a
           rollup not `CHECKS TRUNCATED`. Where the rollup holds a type this cannot read, named
           `CHECKS PARTIALLY UNREAD` in the digest, the status says the check may sit there.
           `status=CHECKS_MISSING` names which. A DIRTY merge runs no pull_request workflow until
           its conflict is resolved. A required check not yet registered holds a BLOCKED merge to
           30 instead, where the rules and the head's rollup were read, not `CHECKS TRUNCATED`. An
           empty rollup read off the head holds a BLOCKED, BEHIND, or DRAFT one, as does a
           rollup holding only types this cannot read.
           46 = an open attested held head with an unresolved thread, whoever opened it, which ends
           the poll at once and outranks 30, 44, and 45, since no check clears it. A thread page cut
           at 100 is read to its end first. `status=THREADS_UNRESOLVED` names the authors.
           49 = no Copilot round covers this head and none was requested. The situation is a
           pull request the review policy hands to a local pass, with no attestation vouching
           for the head, a refusal naming Copilot's default review exclusions on it included. 64 = the write scope could not
           be established or excludes the target, checked before the auto-request or any poll.

Reading is the bulk of this and the writing commands are a trade rather than a free win. A
mutation spelled as a `gh` command in a shell is read by the gh-write-guard PreToolUse hook, and
one this script performs is not. The script removes the guarded failure at its source. Every node
id comes from a live query in the same run, and the owner boundary is enforced in-process. See
.github/copilot-instructions.md for the runbook, and GOVERNANCE.md "Repository Boundaries and
Write Safety" for the rules these commands enforce.
"""

from __future__ import annotations

import argparse
import functools
import io
import itertools
import json
import operator
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.parse
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import gh_graphql as shared
import interrupt
import pr_review_policy as review_policy
import pr_review_promotion as promotion
import pr_review_resolved as resolved
import pr_review_side as side
from pr_review_answers import ack_lines, one_line, report_verdict
from pr_review_base import report_moved
from pr_review_bot import Bots
from pr_review_checks import (
    CHECK_GRACE,
    CHECK_STALL,
    CHECKS_WINDOW,
    WORKFLOW_KEYS_UNAVAILABLE,
    check_nodes,
    checks_never_ran,
    checks_settling,
    checks_stuck,
    held_checks_open,
)
from pr_review_copilot import has_prose
from pr_review_digest import digest_refusal, render, run_log_reading
from pr_review_hold import grace_note, grace_open, pending_line
from pr_review_payload import POLICY_KEY, Node, default_branch, page_files, page_reviews
from pr_review_references import body_references
from pr_review_rounds import (
    ACK_MARKER,
    REVIEWER,
    answered_outside_review,
    attested,
    commit_oid,
    copilot_bot_id,
    copilot_settled,
    describe,
    excluded_refusal,
    files_unread,
    finding_text,
    head_review_done,
    history_entry,
    holds,
    is_open,
    local_cover,
    matching_threads,
    newest_first,
    newest_of,
    newest_request_event,
    open_threads,
    polled_past,
    possible_quota,
    quota_refusal,
    quota_signal,
    refusing_review,
    request_recorded,
    reviewed_head,
    reviewer_login_drift,
    reviewer_nodes,
    reviewer_requested,
    standing_quota,
    stopping_refusal,
    thread_author,
    threads_truncated,
)
from pr_review_settle import settle
from pr_review_title import exit_holds
from run_deadline import run_with_deadline

mutated = shared.mutated

# The directory this script sits in, the anchor every scope answer is read from.
HERE = Path(__file__).resolve().parent


COPILOT_RUN_PATH = "dynamic/agents/copilot-pull-request-reviewer"
RUN_ERROR_TYPE = re.compile(r"errorType: '([a-z_]+)'")
RUN_RATE_LIMIT = re.compile(
    r"(You.ve reached your [^\n]*?rate limit\.[^\n]*?)(?= or switch| Learn More|$)", re.MULTILINE
)
RUN_TRANSIENT = re.compile(r"^.*too many files changed.*$", re.MULTILINE)
ANSI = re.compile(r"\x1b\[[0-9;]*m")
REQUESTS_KEY = "requestState"
ISO_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


# The repository this script is hosted in, where an unrecognized shape is fixed, not where it was seen.
HUB = "ptr727/ProjectTemplate"

# How many of the newest reviews and comments both queries read, held equal to the queries by a test.
WINDOW = 100

FILES_WINDOW = 100
READ_RETRY_DELAYS = (2, 5)
ATTEST_HEAD_DELAYS = (3, 5, 10, 15, 15, 12)
_attest_sleep = time.sleep
# What a git ref may not hold before it is interpolated into a REST path.
# Refused rather than allow-listed, since git permits more than a branch name usually carries.
# The set refused is what changes the path: `#`, `?`, `%`, whitespace, and control characters.
UNSAFE_REF = re.compile(r"[\s#?%]|[\x00-\x1f\x7f]")
# A dot segment travels up the path and reaches another repository.
DOT_SEGMENT = re.compile(r"(?:^|/)\.\.(?:/|$)")


# How many pull requests, and how much reviewer history within each, the repo-wide history read covers.
# Smaller than WINDOW and without a `hasPreviousPage` guard, since this is a best-effort signal.
HISTORY_PRS = 20
HISTORY_REVIEWS = 20
HISTORY_COMMENTS = 5

# The one-time widened retry `copilot_history` makes where HISTORY_PRS carries no Copilot activity.
# GitHub's connection ceiling for a single `first`, so further reach would need pagination.
HISTORY_PRS_WIDE = 100

# Liveness query: timestamps and ids only, no bodies, plus the reviewer's non-review answers.
Q_LIVE = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){
    id headRefOid state baseRefName baseRepository{ defaultBranchRef{ name } }
    reviews(last:100){ nodes{ author{login} state commit{oid} submittedAt } pageInfo{ hasPreviousPage } }
    comments(last:100){ nodes{ author{login} createdAt } pageInfo{ hasPreviousPage } }
    reviewRequests(first:10){ nodes{ requestedReviewer{ __typename ... on Bot{login} ... on User{login} } } }
  }}}
"""

# The reviewer's own review and comment history, read live from the repository's pull requests.
# Two callers share it: the bot id lookup, and the repo-wide recency reading that needs the timestamps.
# Ordered by `UPDATED_AT` so a re-reviewed older pull request stays inside the window.
# `$prs` is a variable so one document serves both widths, and no `states` argument means merged pull requests count.
Q_BOT_ID = """
query($o:String!,$r:String!,$prs:Int!,$reviews:Int!,$comments:Int!){
  repository(owner:$o,name:$r){
    pullRequests(first:$prs, orderBy:{field:UPDATED_AT, direction:DESC}){
      nodes{ number
        reviews(last:$reviews){ nodes{ author{ __typename login ... on Bot{ id } } state body submittedAt } }
        comments(last:$comments){ nodes{ author{ login } body createdAt } }
      } } } }
"""

REQUEST_STATE = """
    reviewRequests(first:100){ nodes{ requestedReviewer{ __typename ... on Bot{login} ... on User{login} } } }
    timelineItems(last:100, itemTypes:[REVIEW_REQUESTED_EVENT]){ nodes{
      ... on ReviewRequestedEvent{ id createdAt requestedReviewer{ __typename ... on Bot{login} ... on User{login} } } } }
"""
Q_REQUEST_STATE = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ id __REQUEST_STATE__ }}}
""".replace("__REQUEST_STATE__", REQUEST_STATE)
M_REQUEST_REVIEWS = """
mutation($pr:ID!,$bot:ID!){
  requestReviews(input:{pullRequestId:$pr, botIds:[$bot], union:true}){ pullRequest{ id __REQUEST_STATE__ } }}
""".replace("__REQUEST_STATE__", REQUEST_STATE)

# The rollup rides this query and hangs off the last commit, which a case holds equal to `headRefOid`.
HELD_FIELDS = """
    headRefOid baseRefName state mergeable mergeStateStatus mergedAt closedAt headRefName mergeCommit{ oid }
    baseRepository{ nameWithOwner defaultBranchRef{ name } } headRepository{ nameWithOwner } title author{login}
    reviews(last:100){ nodes{ id author{login} state commit{oid} submittedAt body } pageInfo{ hasPreviousPage } }
    comments(last:100){ nodes{ author{login} authorAssociation createdAt body isMinimized updatedAt } pageInfo{ hasPreviousPage } }
    reviewRequests(first:10){ nodes{ requestedReviewer{ __typename ... on Bot{login} ... on User{login} } } }
    commits(last:1){ nodes{ commit{ oid statusCheckRollup{ state
      contexts(first:__CHECKS_WINDOW__){ pageInfo{ hasNextPage } nodes{
        __typename
        ... on CheckRun{ name status conclusion startedAt completedAt isRequired(pullRequestNumber:$n)
          checkSuite{ databaseId status app{ slug databaseId } workflowRun{ databaseId workflow{ databaseId } } } }
        ... on StatusContext{ context state createdAt isRequired(pullRequestNumber:$n) creator{ login } }
      }}}
      checkSuites(last:50){ nodes{ databaseId status createdAt app{ slug } workflowRun{ databaseId workflow{ databaseId } } } }
    }}}
""".replace("__CHECKS_WINDOW__", str(CHECKS_WINDOW))
Q_HELD = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ __HELD_FIELDS__
    reviewThreads(first:100){ nodes{ isResolved comments(first:1){ nodes{ author{login} } } } pageInfo{ hasNextPage } }
  }}}
""".replace("__HELD_FIELDS__", HELD_FIELDS)
Q_FULL = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ __HELD_FIELDS__ baseRefOid baseRef{ target{ oid } }
    body number reviewThreads(first:100){ nodes{ id isResolved isOutdated __LATE_FIELDS__
      comments(first:1){ nodes{ author{login} path line startLine body fullDatabaseId pullRequestReview{ id } } } } pageInfo{ hasNextPage } }
    files(first:__FILES_WINDOW__){ pageInfo{ hasNextPage endCursor } nodes{ path additions deletions changeType } }
  }}}
""".replace("__HELD_FIELDS__", HELD_FIELDS).replace("__FILES_WINDOW__", str(FILES_WINDOW))
Q_FULL = Q_FULL.replace("__LATE_FIELDS__", resolved.FIELDS)
Q_FILES = """
query($o:String!,$r:String!,$n:Int!,$after:String){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ headRefOid
    files(first:__FILES_WINDOW__, after:$after){ pageInfo{ hasNextPage endCursor } nodes{ path additions deletions changeType } }
  }}}
""".replace("__FILES_WINDOW__", str(FILES_WINDOW))
Q_REVIEWS = """
query($o:String!,$r:String!,$n:Int!,$after:String){
  repository(owner:$o,name:$r){ pullRequest(number:$n){
    reviews(first:__WINDOW__, after:$after){ nodes{ __FIELDS__ } pageInfo{ hasNextPage endCursor } }
  }}}
""".replace("__WINDOW__", str(WINDOW))
Q_REVIEWS_LIVE = Q_REVIEWS.replace("__FIELDS__", "author{login} state commit{oid} submittedAt")
Q_REVIEWS_HELD = Q_REVIEWS.replace(
    "__FIELDS__", "id author{login} state commit{oid} submittedAt body"
)
# Substituted rather than interpolated, because GraphQL is braces from end to end.


# The description and the branch it describes, read together so neither is stale against the other.
Q_CLAIMS = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ headRefOid body }}}
"""
# What a reference reads as where GitHub never answered for it.
UNREAD = "unread"
# Longer than the ordinary read's, since this one downloads a repository.
TARBALL_TIMEOUT = 120

# Threads for the reply path, paginated, with `line` read for the confirmation line and not for matching.
Q_THREADS = """
query($o:String!,$r:String!,$n:Int!,$after:String){
  repository(owner:$o,name:$r){ pullRequest(number:$n){
    reviewThreads(first:100, after:$after){
      nodes{ id isResolved __LATE_FIELDS__ comments(first:1){ nodes{ author{login} body } } }
      pageInfo{ hasNextPage endCursor } }
  }}}
""".replace("__LATE_FIELDS__", resolved.FIELDS)

# The PR id for a conversation comment is read in the same run that writes it.
Q_COMMENT_TARGET = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ id url } }}
"""

Q_ATTEST_TARGET = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ headRefOid baseRefName } }}
"""
Q_ATTEST_BRANCH = """
query($o:String!,$r:String!,$n:Int!){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ state headRefName headRepository{ url } } }}
"""
LOCAL_REVIEW = Path(__file__).resolve().parent / "local_review.py"

# The conversation-comment and thread mutations the runbook publishes.
# `url` is fetched because it confirms the comment or reply carried a body.
M_COMMENT = """
mutation($subjectId:ID!,$body:String!){
  addComment(input:{subjectId:$subjectId, body:$body}){
    commentEdge{ node{ id url body } } }}
"""
M_REPLY = """
mutation($threadId:ID!,$body:String!){
  addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$threadId, body:$body}){
    comment{ id url body } }}
"""
M_RESOLVE = """
mutation($threadId:ID!){
  resolveReviewThread(input:{threadId:$threadId}){ thread{ id isResolved } }}
"""


def gh_graphql(query: str, **variables: object) -> Node:
    """Run one GraphQL document and return its `data`, ending the run on a failed read.

    The transport raises `GraphQLError` and never exits, so a failed read prints its detail and
    ends the run at exit 1. Only an error set made of `workflowRun` paths is tolerated. A response
    holding a null node ends the run too, after a query is read again on `READ_RETRY_DELAYS`. A
    mutation is never sent twice.
    """

    def send() -> shared.Response | shared.NullNodeError:
        try:
            return shared.request(query, variables, tolerate=shared.workflow_run_error)
        except shared.NullNodeError as exc:
            return exc
        except shared.GraphQLError as exc:
            sys.stderr.write(exc.detail)
            raise SystemExit(str(exc)) from exc

    reads = shared.is_read(query)
    delays = READ_RETRY_DELAYS if reads else ()
    response = backoff(send(), send, lambda r: isinstance(r, shared.NullNodeError), delays=delays)
    if isinstance(response, shared.NullNodeError):
        sent = "" if reads else ", though the write it answers was sent"
        raise SystemExit(f"{response}, so the response is unread{sent}")
    data = response.data
    if response.tolerated:
        sys.stderr.write("gh graphql: workflowRun unreadable, checks are not deduped by workflow\n")
        data[WORKFLOW_KEYS_UNAVAILABLE] = True
    return data


def unconfirmed(status: str, why: str, response: Node, code: int) -> int:
    """Print why a write is unconfirmed, then the response it returned, and return `code`."""
    print(f"status={status} {why}")
    print(f"  response: {json.dumps(response)[:400]}")
    return code


def gql(query: str, owner: str, repo: str, num: int, policy: bool = True) -> Node:
    data = gh_graphql(query, o=owner, r=repo, n=num)
    pr: Node = data["repository"]["pullRequest"]
    if data.get(WORKFLOW_KEYS_UNAVAILABLE) and isinstance(pr, dict):
        pr[WORKFLOW_KEYS_UNAVAILABLE] = True
    if policy and isinstance(pr, dict) and pr.get("baseRefName"):
        rules: Bots = review_policy.policy_for(
            owner, repo, pr["baseRefName"], reread, answered_absent
        )
        pr[POLICY_KEY] = rules
    pages = Q_REVIEWS_LIVE if query == Q_LIVE else Q_REVIEWS_HELD
    page_reviews(pr, functools.partial(follow, pages, owner, repo, num, "reviews", strict=True))
    return pr


def follow(
    query: str,
    owner: str,
    repo: str,
    num: int,
    connection: str,
    after: str | None = None,
    strict: bool = False,
) -> Iterator[Node]:
    """Each page of the pull request's `connection`, from the one past `after` to the last.

    `strict` ends the run on a page carrying no `hasNextPage`, rather than reading it as the last.
    """

    def fetch(cursor: str | None) -> Node:
        extra: dict[str, str] = {"after": cursor} if cursor else {}
        return gh_graphql(query, o=owner, r=repo, n=num, **extra)

    try:
        yield from shared.walk(
            fetch, ("repository", "pullRequest", connection), after, strict_page=strict
        )
    except shared.GraphQLError as exc:
        sys.stderr.write(exc.detail)
        raise SystemExit(str(exc)) from exc


def copilot_history(owner: str, repo: str) -> list[tuple[int, Node]]:
    """The reviewer's own reviews and comments across the most recently updated pull requests.

    Newest activity first, whichever connection it came from. Read at HISTORY_PRS and, where that
    carries no usable bot id, read again at HISTORY_PRS_WIDE. A long outage or a comment-only
    window therefore does not read as a repository that never saw a Copilot review.
    """
    entries = _copilot_history_window(owner, repo, HISTORY_PRS)
    if entries and copilot_bot_id(entries) is not None:
        return entries
    return _copilot_history_window(owner, repo, HISTORY_PRS_WIDE)


def _copilot_history_window(owner: str, repo: str, prs: int) -> list[tuple[int, Node]]:
    """One read of `copilot_history`'s traversal over the `prs` most recently updated pull
    requests.

    Entries pair with their pull request number and sort by timestamp. Nothing is filtered out, the
    caller's own pull request included. A plain comment is tagged `_kind` so `copilot_bot_id` can
    tell it from a formal review.
    """
    data = gh_graphql(
        Q_BOT_ID, o=owner, r=repo, prs=prs, reviews=HISTORY_REVIEWS, comments=HISTORY_COMMENTS
    )
    nodes = ((data.get("repository") or {}).get("pullRequests") or {}).get("nodes") or []
    entries = []
    for node in nodes:
        number = node.get("number")
        for review in (node.get("reviews") or {}).get("nodes") or []:
            author = review.get("author") or {}
            if author.get("__typename") == "Bot" and author.get("login") == REVIEWER:
                entries.append(history_entry(number, review, "review"))
        for comment in (node.get("comments") or {}).get("nodes") or []:
            if (comment.get("author") or {}).get("login") == REVIEWER:
                entries.append(history_entry(number, comment, "comment"))
    return newest_first(entries)


def request_copilot_review(
    owner: str, repo: str, num: int, pr_node_id: str, bot_id: str | None, settle: float
) -> tuple[str, bool | None]:
    """Ask Copilot to review the current head, and say in one line what happened.

    `union:true` adds the bot to the request set, so a human reviewer stays requested. A failed
    mutation raises as every other write does. Finding no bot id is the one quiet path.

    The second value is `request_recorded` over the state before and after the request, None where
    nothing was requested. An unrecorded answer is read once more `settle` seconds later.
    """
    if not bot_id:
        return (
            (
                f"no Copilot review found across the last {HISTORY_PRS} or, widened once for "
                f"exactly this reason, the last {HISTORY_PRS_WIDE} most-recently-updated pull "
                "requests to read the reviewer bot id from, so nothing was requested here, "
                "polling only. Seed one via the UI if this repository has never had one at all."
            ),
            None,
        )
    before = gh_graphql(Q_REQUEST_STATE, o=owner, r=repo, n=num)["repository"]["pullRequest"]
    answer = gh_graphql(M_REQUEST_REVIEWS, pr=pr_node_id, bot=bot_id)
    after = mutated(answer, "requestReviews", "pullRequest")
    state = backoff(
        after,
        lambda: gh_graphql(Q_REQUEST_STATE, o=owner, r=repo, n=num)["repository"]["pullRequest"],
        lambda p: request_recorded(before, p or {}) is False,
        delays=(settle,),
    )
    recorded = request_recorded(before, state or {})
    line = f"requested a Copilot review on the current head (bot {bot_id})"
    return line, recorded


@functools.cache
def run_cause(owner: str, repo: str, oid: str, before: str) -> tuple[str, str, str] | None:
    """The error type, rate-limit sentence, and transient-failure line the reviewer's failed run logged.

    The run read is the newest failed one on that commit created no later than the review. Each
    part is empty where the log holds none of it. None wherever any read fails or finds nothing.
    Memoized for the run.
    """
    if not oid or not ISO_STAMP.fullmatch(before):
        return None
    proc = gh_rest(
        f"repos/{owner}/{repo}/actions/runs?event=dynamic&head_sha={oid}&per_page=50",
        f'[.workflow_runs[] | select(.path == "{COPILOT_RUN_PATH}" and .conclusion == "failure"'
        f' and .created_at <= "{before}")] | max_by(.created_at) | .id // empty',
    )
    run = proc.stdout.strip()
    if proc.returncode != 0 or not run.isdigit():
        return None
    proc = gh_rest(f"repos/{owner}/{repo}/actions/runs/{run}/jobs", ".jobs[0].id // empty")
    job = proc.stdout.strip()
    if proc.returncode != 0 or not job.isdigit():
        return None
    proc = gh_rest(f"repos/{owner}/{repo}/actions/jobs/{job}/logs", raw=True)
    if proc.returncode != 0:
        return None
    log = ANSI.sub("", proc.stdout)
    kinds: list[str] = RUN_ERROR_TYPE.findall(log)
    said = RUN_RATE_LIMIT.search(log)
    fetch: list[str] = RUN_TRANSIENT.findall(log)
    if not kinds and not fetch:
        return None
    kind = "rate_limit" if "rate_limit" in kinds else kinds[-1] if kinds else ""
    return kind, said.group(1).strip() if said else "", fetch[-1].strip() if fetch else ""


def node_cause(owner: str, repo: str, node: Node) -> tuple[str, str, str] | None:
    """`run_cause` for an error refusal's own commit and submission time, else None."""
    if not possible_quota(node):
        return None
    return run_cause(owner, repo, commit_oid(node) or "", node.get("submittedAt") or "")


def confirmed_quota(owner: str, repo: str, node: Node) -> str:
    """The run log's rate-limit sentence where an error refusal's run logged a rate limit, else ""."""
    cause = node_cause(owner, repo, node)
    if cause is None or cause[0] != "rate_limit":
        return ""
    return one_line(cause[1]) or "the run logged a rate limit and stated no reset time"


def transient_error(owner: str, repo: str, node: Node) -> str:
    """The run log's transient-failure line where an error refusal's run logged no rate limit, else "".

    A logged rate limit wins, since a re-request into a reached limit spends quota.
    """
    cause = node_cause(owner, repo, node)
    if cause is None or cause[0] == "rate_limit":
        return ""
    return cause[2]


def transient_state(owner: str, repo: str, num: int, pr: Node, node: Node) -> tuple[str, str]:
    """Where an error refusal stands on its one re-request, and its run log's transient line.

    The state is `owed` until a request postdates the refusal, then `pending` while one is
    requested, else `sent`. It is `spent` where the round before was an error refusal too. Both
    parts are empty where the refusal is no error refusal or its log names no transient failure.
    The request read is kept on `pr`, so the digest and the exit read one answer.
    """
    line = one_line(transient_error(owner, repo, node)) if possible_quota(node) else ""
    if not line:
        return "", ""
    revs = reviewer_nodes(pr, "reviews")
    at = next((i for i, n in enumerate(revs) if n is node), 0)
    before = newest_of(revs[:at])
    if before is not None and possible_quota(before):
        return "spent", line
    if REQUESTS_KEY not in pr:
        pr[REQUESTS_KEY] = gh_graphql(Q_REQUEST_STATE, o=owner, r=repo, n=num)["repository"][
            "pullRequest"
        ]
    state = pr[REQUESTS_KEY]
    newest = newest_request_event(state)
    made = next(
        (
            n.get("createdAt") or ""
            for n in state["timelineItems"]["nodes"]
            if n.get("id") == newest
        ),
        "",
    )
    if made <= (node.get("submittedAt") or ""):
        return "owed", line
    return ("pending" if reviewer_requested(pr) else "sent"), line


def full_read(owner: str, repo: str, num: int, pr: Node | None = None) -> Node:
    """The full payload with its files paged, re-read while they are unread, and its push stamp."""

    def read(held: Node | None = None) -> Node:
        fresh = gql(Q_FULL, owner, repo, num) if held is None else held
        page_files(fresh, functools.partial(follow, Q_FILES, owner, repo, num, "files"))
        return fresh

    pr = backoff(read(pr), read, files_unread, delays=READ_RETRY_DELAYS)
    carries = functools.partial(carries_develop, owner, repo)
    return promotion.attach(side.pushed(pr, gh_rest), owner, repo, num, follow, carries)


def carries_develop(owner: str, repo: str, pr: Node) -> bool:
    """Whether `pr`'s head holds a `develop` commit its default branch lacks, ending the run unread."""
    sys.modules.setdefault("pr_review", sys.modules[__name__])
    import pr_merge_promotions
    from pr_cleanup_rest import CleanupUnread

    try:
        return pr_merge_promotions.carries_develop(
            owner, repo, default_branch(pr), pr["headRefOid"]
        )
    except CleanupUnread as exc:
        raise SystemExit(str(exc)) from exc


def reread_json(path: str, jq: str) -> object:
    """One REST read whose filter emits JSON, parsed, re-read on the `READ_RETRY_DELAYS` schedule.

    None wherever nothing parseable came back, an absence GitHub answered included.
    """
    return parsed_json(reread(path, jq))


def reread(path: str, jq: str) -> CompletedProcess[str]:
    """The last of `reread_json`'s reads, whole, so a caller can say why nothing parsed."""
    read = functools.partial(gh_rest, path, jq)
    return backoff(
        read(),
        read,
        lambda p: not answered_absent(p) and parsed_json(p) is None,
        delays=READ_RETRY_DELAYS,
    )


def parsed_json(proc: CompletedProcess[str]) -> object:
    """The read's JSON, or None where it failed or printed nothing parseable."""
    if proc.returncode != 0:
        return None
    try:
        return json.loads(proc.stdout.strip())
    except json.JSONDecodeError:
        return None


def required_for(
    pr: Node, owner: str, repo: str, states: frozenset[str] = frozenset({"BLOCKED"})
) -> frozenset[tuple[str, int | None]]:
    """The required entries a merge in one of `states` can lack, empty wherever none can matter."""
    if not is_open(pr) or pr.get("mergeStateStatus") not in states:
        return frozenset()
    return required_contexts(owner, repo, pr.get("baseRefName") or "") or frozenset()


def safe_ref(ref: str) -> bool:
    """Whether `ref` can be interpolated into a REST path without changing the path."""
    return not UNSAFE_REF.search(ref) and not DOT_SEGMENT.search(ref)


@functools.cache
def required_contexts(owner: str, repo: str, base: str) -> frozenset[tuple[str, int | None]] | None:
    """Every status check the base branch's rules require, or None where it was unread.

    Each is a (context, integration id) pair, the id None where the rule binds no app. Read from
    the rules, since the rollup lists only registered checks. None wherever the read did not
    happen, a malformed integration id, or a full page of a hundred rules. Memoized for the run.
    """
    safe = base and safe_ref(base)
    read = (
        reread_json(
            f"repos/{owner}/{repo}/rules/branches/{urllib.parse.quote(base, safe='')}?per_page=100",
            '{n: length, c: [.[] | select(.type=="required_status_checks")'
            " | .parameters.required_status_checks[] | [.context, .integration_id]]}",
        )
        if safe
        else None
    )
    answer = read if isinstance(read, dict) else {}
    entries = answer.get("c")
    if (
        not isinstance(entries, list)
        or not all(
            isinstance(e, list)
            and len(e) == 2
            and isinstance(e[0], str)
            and e[0]
            and (
                e[1] is None or (isinstance(e[1], int) and not isinstance(e[1], bool) and e[1] > 0)
            )
            for e in entries
        )
        or answer.get("n", 100) >= 100
    ):
        print(
            f"note: the rules for {base} were unread, so which checks they require is unknown and "
            "this wait cannot judge one that has not registered."
        )
        return None
    return frozenset((e[0], e[1]) for e in entries)


def liveness(pr: Node, min_rounds: int = 0) -> tuple[bool, Node | None, list[str]]:
    """Return (head_review_done, answered_outside_review, reviewer_login_drift) off one payload.

    The three readings `wait`'s Copilot poll stops on, shared by its first evaluation and every
    re-read. `Q_LIVE` carries the authors, so drift costs no extra call. A `min_rounds` of 0 reads
    as `reviewed_head`. A pull request no longer open reads as done, which ends the poll.
    """
    done = head_review_done(pr, min_rounds) or not is_open(pr)
    return done, answered_outside_review(pr), reviewer_login_drift(pr)


def live_state(
    owner: str, repo: str, num: int, min_rounds: int = 0
) -> tuple[bool, Node | None, list[str]]:
    """Return `liveness` off one fresh `Q_LIVE`, since a push during the wait moves the head."""
    return liveness(gql(Q_LIVE, owner, repo, num), min_rounds)


def digest(
    owner: str,
    repo: str,
    num: int,
    seen: set[str] | None = None,
    pr: Node | None = None,
    now: datetime | None = None,
    grace: float = CHECK_GRACE,
    stall: float = CHECK_STALL,
    checks: list[Node] | None = None,
    fields_out: list[tuple[str, object]] | None = None,
) -> tuple[str, int]:
    """Read what the digest needs, unless the caller supplied it, and render it.

    The caller passes its own readings so the exit code agrees with what was printed. `now` is a
    parameter so a case can hold a check at a known age.
    """
    pr = full_read(owner, repo, num) if pr is None else pr
    now = datetime.now(UTC) if now is None else now
    checks = check_nodes(pr) if checks is None else checks
    refusal = digest_refusal(pr)
    quota = confirmed_quota(owner, repo, refusal) if refusal else ""
    reading = ""
    if refusal and possible_quota(refusal) and not quota:
        reading = run_log_reading(*transient_state(owner, repo, num, pr, refusal)) or (
            "  RUN LOG READING: possible quota. The run log was unread or names neither a rate "
            "limit nor a transient fetch failure"
        )
    rest = (quota, reading, seen, HUB, WINDOW, fields_out)
    text, unresolved = render(owner, repo, num, pr, checks, now, grace, stall, *rest)
    replies = resolved.late_lines(whole_threads(owner, repo, num, pr), owner, repo, num)
    return "\n".join([text, *map(one_line, replies)]), unresolved


def origin_owner() -> str | None:
    """The owner `git remote get-url origin` yields against this script's own directory, or None."""
    # An inherited GIT_DIR, GIT_COMMON_DIR, or GIT_CONFIG* name can point the probe at another repository's config or inject an `insteadOf` rewrite.
    # The environment is stripped rather than cleared, since git needs PATH and HOME.
    # An inherited HOME, XDG_CONFIG_HOME, or PATH is not closable here, since its holder already controls the writer.
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")
        and not k.startswith("GIT_CONFIG")
    }
    argv = ["git", "-C", str(HERE), "remote", "get-url", "origin"]
    try:
        url: str = _run(
            argv, 5, "git could not be run", text=True, encoding="utf-8", env=env
        ).stdout
    # `_run` returns a missing git or a timeout as no output, and a decode error lands here.
    except Exception:  # noqa: BLE001
        return None
    slug = shared.origin_slug(url.strip())
    return slug.split("/")[0] if slug else None


def in_scope(target_owner: str) -> tuple[bool, str]:
    """Whether writing to `target_owner` is in scope here, with the reason where it is not.

    The same owner covers the origin and every sibling. A different owner is refused outright
    rather than granted by an environment variable, since the caller could set it for itself. The
    cross-owner case belongs on the runbook's explicit `gh` path, where the `gh-write-guard` hook
    adjudicates it.
    """
    origin = origin_owner()
    if origin is None:
        return False, (
            "this script got no owner from `git remote get-url origin` against the directory "
            f"it sits in, {HERE}, so the owner a write would stay within cannot be "
            "established, and an unverified scope is not a scope. That directory is this "
            "script's own rather than the working directory, so a readable `origin` in the "
            "working directory says nothing about this, and the remedy for a copy of this "
            "script sitting outside a checkout is to run the copy that lives inside a hub "
            "checkout instead of this one"
        )
    if target_owner.lower() != origin:
        return False, (
            f"the target is under {target_owner}, and `git remote get-url origin`, run against "
            f"the directory this script sits in, {HERE}, named {origin}. A different owner is "
            "the shape this refuses outright: take it through the runbook mutations, where the "
            "write-guard hook reads the maintainer grant"
        )
    return True, ""


def not_written(status: str, why: str, code: int, *details: str) -> int:
    """Print a refusal that wrote nothing, then each detail line, and return `code`."""
    print(f"status={status} nothing was written: {why}")
    for line in details:
        print(line)
    return code


def scope_refusal(owner: str) -> int:
    """64 once the refusal is printed where writing to `owner` is out of scope, else 0."""
    ok, why = in_scope(owner)
    return 0 if ok else not_written("OUT_OF_SCOPE", why, 64)


def every_thread(owner: str, repo: str, num: int) -> list[Node]:
    """Every review thread, resolved or not, following the cursor to the end."""
    out: list[Node] = []
    for pr in follow(Q_THREADS, owner, repo, num, "reviewThreads"):
        out += pr["reviewThreads"]["nodes"]
    return out


def whole_threads(owner: str, repo: str, num: int, pr: Node) -> list[Node]:
    """Every thread in `pr`, walking every page where its thread read was cut.

    The answer is kept on `pr` as `_threads`, since the poll judges one read more than once.
    """
    if "_threads" not in pr:
        cut = threads_truncated(pr)
        pr["_threads"] = every_thread(owner, repo, num) if cut else pr["reviewThreads"]["nodes"]
    threads: list[Node] = pr["_threads"]
    return threads


def open_on_head(owner: str, repo: str, num: int, pr: Node) -> list[Node]:
    """Every unresolved thread in `pr`, off the whole thread list."""
    return open_threads(whole_threads(owner, repo, num, pr))


def comment_on_pr(owner: str, repo: str, num: int, body: str) -> int:
    """Post one PR conversation comment and confirm the returned comment. Returns an exit code."""
    if refused := scope_refusal(owner):
        return refused

    target = gql(Q_COMMENT_TARGET, owner, repo, num)
    if not target or not target.get("id") or not target.get("url"):
        return not_written(
            "TARGET_NOT_READ",
            f"{owner}/{repo} #{num} did not return a pull request id and URL, so the mutation "
            "has no verified target",
            65,
        )

    body = body.replace("\r\n", "\n").replace("\r", "\n")
    send = functools.partial(gh_graphql, M_COMMENT, subjectId=target["id"])
    comment, confirmed = side.post_comment(send, mutated, body)
    if not confirmed:
        return unconfirmed(
            "COMMENT_NOT_CONFIRMED",
            "the response returned no URL or a different body. Inspect the PR conversation "
            "before retrying, since the write may have landed.",
            comment,
            66,
        )
    print(f"commented: {comment['url']}")
    print("status=COMMENTED")
    return 0


def attest(owner: str, repo: str, num: int, checkout: str) -> int:
    """Publish that a recorded local pass covers this pull request's head. Returns an exit code.

    The `local_review.py` receipt lives in the checkout's git directory, which GitHub cannot read,
    so this posts a comment the gate can read. It first checks all of these:

    - The checkout's HEAD is the pull request's head.
    - The checkout holds no change beyond that commit.
    - Its merge base is the pull request's own.
    - `local_review.py status` reports a current pass against the base.

    The first two are read again after the check returns.
    """
    if refused := scope_refusal(owner):
        return refused
    target = gql(Q_ATTEST_TARGET, owner, repo, num, policy=False) or {}
    head, base = target.get("headRefOid") or "", target.get("baseRefName") or ""
    if not head or not base:
        return not_written(
            "TARGET_NOT_READ",
            f"{owner}/{repo} #{num} did not return its head commit and base branch",
            65,
        )
    local = _git(checkout, "rev-parse", "HEAD")
    dirty = _git(
        checkout, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"
    )
    if local.returncode != 0 or dirty.returncode != 0:
        return not_written("CHECKOUT_NOT_READ", f"{checkout} is not a readable checkout", 67)
    registered = True
    if local.stdout.strip() != head:
        head, registered = await_registered_head(
            owner, repo, num, checkout, local.stdout.strip(), head
        )
    if local.stdout.strip() != head:
        return not_written(
            "CHECKOUT_NOT_THE_HEAD",
            f"the checkout is at {local.stdout.strip()[:8]} and the pull request's head is "
            f"{head[:8]}, so push or fetch until they agree"
            + ("" if registered else ". The push landed and GitHub had not registered it yet"),
            67,
        )
    if dirty.stdout.strip():
        return not_written(
            "CHECKOUT_NOT_THE_HEAD",
            "the checkout holds changes the head commit does not, so a pass over it does not "
            "describe what was pushed",
            67,
        )
    if not safe_ref(base):
        return not_written(
            "MERGE_BASE_NOT_READ",
            f"the base branch {base!r} carries a character that would change the compare path "
            "rather than travel along it",
            67,
        )
    ours = _git(checkout, "merge-base", f"refs/remotes/origin/{base}", "HEAD")
    theirs = gh_rest(
        f"repos/{owner}/{repo}/compare/{base}...{head}", ".merge_base_commit.sha // empty"
    )
    if ours.returncode != 0 or theirs.returncode != 0 or not theirs.stdout.strip():
        return not_written(
            "MERGE_BASE_NOT_READ",
            f"the merge base with {base} could not be read in the checkout or from GitHub, so "
            "the pass's scope cannot be compared with the pull request's",
            67,
            f"  {(ours.stderr or theirs.stderr).strip()[:400]}",
        )
    if ours.stdout.strip() != theirs.stdout.strip():
        return not_written(
            "CHECKOUT_NOT_THE_HEAD",
            f"the checkout's merge base with origin/{base} is not the pull request's own, so a "
            "pass against it measured a different change set. Fetch, or attest from a checkout "
            "of the pull request's own repository",
            67,
        )
    covered, findings, said = receipt_reading(checkout, base)
    if not covered:
        return not_written(
            "NO_LOCAL_PASS",
            f"`local_review.py status --target {base}` reports no recorded pass covering this "
            "content. Run the local strict review, record it, and attest again",
            68,
            f"  {said.strip()[:400]}",
        )
    after = _git(checkout, "rev-parse", "HEAD")
    still = _git(
        checkout, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"
    )
    if after.stdout.strip() != head or still.returncode != 0 or still.stdout.strip():
        return not_written(
            "CHECKOUT_NOT_THE_HEAD",
            "the checkout moved or changed while the pass was being checked, so the check no "
            "longer describes the head",
            67,
        )
    body = (
        f"A recorded local strict-review pass covers head `{head}`, the content this pull "
        f"request carries at that commit against `{base}`, and it recorded {findings} "
        f"finding{'' if findings == '1' else 's'}.\n\n"
        f"<!-- fleet-local-review: head={head} base={base} findings={findings} -->"
    )
    return comment_on_pr(owner, repo, num, body)


def await_registered_head(
    owner: str, repo: str, num: int, checkout: str, local: str, head: str
) -> tuple[str, bool]:
    """The pull request's head after waiting for GitHub to register a push, and whether it did.

    Applies only where the remote branch tip is the checkout's own commit, so the head is merely
    late. Any other tip, or one that cannot be read, returns at once with the head as read.
    """
    meta = gql(Q_ATTEST_BRANCH, owner, repo, num) or {}
    ref, source = meta.get("headRefName") or "", (meta.get("headRepository") or {}).get("url") or ""
    if not is_open(meta) or not ref or not source or not safe_ref(ref):
        return head, True
    tip = _git(checkout, "ls-remote", source, f"refs/heads/{ref}")
    if tip.returncode != 0 or tip.stdout.split()[:1] != [local]:
        return head, True
    first = head
    for delay in ATTEST_HEAD_DELAYS:
        _attest_sleep(delay)
        read = gql(Q_ATTEST_TARGET, owner, repo, num, policy=False) or {}
        head = read.get("headRefOid") or head
        if head == local:
            return head, True
        if head != first:
            return head, True
    return head, False


def receipt_reading(checkout: str, base: str) -> tuple[bool, str, str]:
    """Whether a recorded pass covers the checkout's content, its findings, and what was read.

    One `local_review.py status` read answers both, so coverage and count describe the same
    receipt. The findings are the covering passes' counts summed, or "unknown" where any recorded
    none, and are shown rather than gated.
    """
    proc = _run(
        [sys.executable, str(LOCAL_REVIEW), "status", "--target", base],
        120,
        "local_review.py could not be run",
        cwd=checkout,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        text=True,
        encoding="utf-8",
    )
    try:
        data: object = json.loads(proc.stdout)
    except ValueError:
        return False, "unknown", proc.stdout or proc.stderr
    if proc.returncode != 0 or not isinstance(data, dict) or data.get("covered") is not True:
        return False, "unknown", proc.stdout or proc.stderr
    if data.get("receiptProblems"):
        return False, "unknown", proc.stdout
    counts = data.get("findings")
    if (
        not isinstance(counts, dict)
        or not counts
        or not all(isinstance(n, int) and n >= 0 for n in counts.values())
    ):
        return True, "unknown", proc.stdout
    return True, str(sum(counts.values())), proc.stdout


def _run(argv: list[str], timeout: float, unrun: str, **options: Any) -> CompletedProcess[Any]:
    """Run one command captured in `shared.pinned_env` unless `env` is passed, an unrun one exiting 1 with `unrun`."""
    try:
        return run_with_deadline(argv, timeout, **{"env": shared.pinned_env(), **options})
    except (OSError, subprocess.SubprocessError):
        return CompletedProcess(argv, 1, "", unrun)


def _git(checkout: str, *args: str) -> CompletedProcess[str]:
    """One read-only git command in `checkout`, returned whole rather than raised."""
    return _run(["git", "-C", checkout, *args], 30, "git could not be run", encoding="utf-8")


POLL_DELAYS = (15, 20, 30, 45, 60, 120)


def backoff[Polled](
    value: Polled,
    read: Callable[[], Polled],
    keep: Callable[[Polled], bool],
    start: float | None = None,
    timeout: float = 0.0,
    delays: Iterable[float] | None = None,
) -> Polled:
    """Re-read `value` on a schedule of delays while `keep` holds and the bound allows.

    `delays` defaults to `POLL_DELAYS`, its last delay repeated only where a clock bounds the loop.
    A finite schedule ends by running out, with no clock where `start` is None. Otherwise `start`
    is a `time.monotonic` reading and `timeout` is in seconds. Each sleep is cut to the time left,
    so no sleep runs past the bound and one read follows it there. Returns the last value read, or
    `value` itself where the poll never sleeps.
    """
    if delays is None:
        repeated = itertools.repeat(POLL_DELAYS[-1]) if start is not None else ()
        delays = itertools.chain(POLL_DELAYS, repeated)
    for delay in delays:
        left = float("inf") if start is None else timeout - (time.monotonic() - start)
        if not keep(value) or left <= 0:
            break
        time.sleep(min(delay, left))
        value = read()
    return value


def reply_to_thread(
    owner: str,
    repo: str,
    num: int,
    match: str,
    body: str,
    path: str | None,
    resolve: bool,
    all_identical: bool = False,
    late_reply: bool = False,
) -> int:
    """Answer the one thread `match` selects, and resolve it where asked. Returns an exit code.

    Every refusal is a stop rather than a fallback: no guessed id, no second-best thread, and no
    resolve on a reply that did not land. A no-match names the count it selected among. That is the
    unresolved threads, or under `late_reply` the resolved ones holding a late reply.

    `all_identical` covers a reviewer posting the same finding as two threads. It answers every
    candidate with the one body, only when they all sit on one file and fold identically.
    """
    if refused := scope_refusal(owner):
        return refused

    every = every_thread(owner, repo, num)
    threads = resolved.late(every) if late_reply else open_threads(every)
    kind = "late-replied" if late_reply else "unresolved"
    hits = matching_threads(threads, match, path)
    if not hits:
        return not_written(
            "NO_MATCH",
            f"no {kind} thread on {owner}/{repo} #{num} carries {match!r}"
            + (f" at {path}" if path else "")
            + f", of {len(threads)} {kind} thread(s) total"
            + ". Widen the words or drop --path rather than reaching for an id, since the "
            f"thread may also be {'answered' if late_reply else 'resolved'} already, which reads "
            "the same from here."
            + ("" if late_reply else " --late-reply selects one `status` names as a late reply."),
            60,
            *(f"  {kind}: {describe(t)}" for t in threads),
        )
    paths = {t.get("path") for t in hits}
    identical = len(paths) == 1 and len({finding_text(t) for t in hits}) == 1
    if len(hits) > 1 and not (all_identical and identical):
        if len(paths) > 1:
            hint = "The candidates sit on different files, so add --path to select one."
        elif identical:
            hint = (
                "Every candidate opens with the same text, so no wording selects one: pass "
                "--all-identical to answer each of them with this body."
            )
        elif all_identical:
            hint = (
                "--all-identical answers only candidates whose opening comments read the same, "
                "and these differ, so quote more of the finding."
            )
        else:
            hint = "Quote more of the finding, or add --path."
        return not_written(
            "AMBIGUOUS",
            f"{len(hits)} {kind} threads carry {match!r}, and picking one of them is the "
            f"failure this avoids rather than a default it can take. {hint}",
            61,
            *(f"  candidate: {describe(t)}" for t in hits),
        )

    for done, target in enumerate(hits):
        code = answer_thread(target, body, resolve)
        if code:
            if len(hits) > 1:
                replied = done + (code == 63)
                print(
                    f"  {replied} of {len(hits)} identical threads are confirmed to carry this reply, "
                    "and none after this one was attempted."
                )
            return code

    count = f" ({len(hits)} identical threads)" if len(hits) > 1 else ""
    if late_reply:
        print(f"status=REPLIED{count} answered in a thread that was resolved already")
        return 0
    if not resolve:
        print(
            f"status=REPLIED{count} answered and left open, since --resolve was not given. "
            "A decline is resolved only once its evidence is in the thread."
        )
        return 0
    print(f"status=REPLIED_AND_RESOLVED{count}")
    return 0


def answer_thread(target: Node, body: str, resolve: bool) -> int:
    """Reply to one selected thread and resolve it where asked. Returns 0, or an exit code."""
    print(f"answering: {describe(target)}")
    reply = mutated(
        gh_graphql(M_REPLY, threadId=target["id"], body=body), "addPullRequestReviewThreadReply"
    )
    comment = mutated(reply, "comment")
    # The url says a reply carried a body, and resolving past an empty one closes the thread with nothing in it.
    if not comment.get("url") or not (comment.get("body") or "").strip():
        return unconfirmed(
            "REPLY_NOT_CONFIRMED",
            "the reply returned no url or an empty body, so this run did not resolve this thread and the "
            "answer is not recorded. Read the response below before retrying, since a write "
            "that appears to fail may have taken on the server.",
            reply,
            62,
        )
    print(f"replied: {comment['url']}")

    if not resolve:
        return 0

    thread = mutated(gh_graphql(M_RESOLVE, threadId=target["id"]), "resolveReviewThread", "thread")
    if not thread.get("isResolved"):
        return unconfirmed(
            "RESOLVE_NOT_CONFIRMED",
            "the reply landed and the resolve did not report the thread resolved, so it is "
            "still open and the answer is already posted.",
            thread,
            63,
        )
    return 0


def gh_rest(path: str, jq: str | None = None, raw: bool = False) -> CompletedProcess[str]:
    """One GET, returned whole so a 404 is an answer, and read again on a failure `transport_failed` names.

    `raw` is a job log, which newer `gh` prints only with `--allow-escape-sequences`.
    """
    argv = ["gh", "api", path] + (["--jq", jq] if jq else [])
    if raw and gh_takes_escape_flag():
        argv.append("--allow-escape-sequences")
    return _gh_run(argv, raw)


@functools.cache
def gh_takes_escape_flag() -> bool:
    """Whether this `gh` accepts `--allow-escape-sequences`, answered by its own exit status."""
    return _gh_run(["gh", "api", "--allow-escape-sequences", "--help"], False).returncode == 0


def _gh_run(argv: list[str], raw: bool) -> CompletedProcess[str]:
    """Run one `gh` read, again after a failure `transport_failed` names, a log decoded leniently as the runner's own."""
    kw = {"text": True, "encoding": "utf-8", "errors": "replace" if raw else "strict"}
    pick = operator.attrgetter("returncode", "stdout", "stderr")
    code, out, err = shared.run_read(
        argv, run=lambda c: pick(_run(c, 30, "gh could not be run", **kw))
    )
    return CompletedProcess(argv, code, out, err)


def answered_absent(proc: CompletedProcess[str]) -> bool:
    """Whether GitHub said the object is not there, as opposed to nothing having been read."""
    return shared.said_absent(proc.stderr)


def commit_state(owner: str, repo: str, sha: str, head: str) -> str:
    """The empty string where `head` carries `sha`, `UNREAD` where nothing was read, else why not."""
    proc = gh_rest(f"repos/{owner}/{repo}/compare/{sha}...{head}", ".status")
    if proc.returncode == 0:
        status = proc.stdout.strip()
        if status in ("identical", "ahead"):
            return ""
        return (
            f"{owner}/{repo} carries the commit and this head does not descend from it ({status})"
        )
    if answered_absent(proc):
        return f"{owner}/{repo} carries no such commit"
    return UNREAD


def head_carries(owner: str, repo: str, head: str, refs: list[str]) -> set[str] | None:
    """Which of `refs` appear anywhere in the tree at `head`, or None where nothing was read.

    Read at the head commit, since the branch need not be fetched here. The whole tree is searched,
    since `uses:` lines also sit in catalog snippets and docs, and one archive is one request.
    """
    proc = _run(
        ["gh", "api", f"repos/{owner}/{repo}/tarball/{head}"],
        TARBALL_TIMEOUT,
        "gh could not be run",
    )
    if proc.returncode != 0:
        return None
    needles = {r: r.encode() for r in refs}
    found: set[str] = set()
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:gz") as archive:
            for member in archive:
                if not member.isfile():
                    continue
                handle = archive.extractfile(member)
                if handle is None:
                    continue
                # Matched as bytes, so an undecodable file is searched rather than skipped.
                blob = handle.read()
                found |= {r for r, n in needles.items() if r not in found and n in blob}
                if len(found) == len(needles):
                    break
    except (tarfile.TarError, OSError, EOFError):
        return None
    return found


def check_claims(owner: str, repo: str, num: int) -> int:
    """Report every reference the description makes that its own head tree does not carry."""
    pr = gql(Q_CLAIMS, owner, repo, num)
    head, body = pr["headRefOid"], pr.get("body") or ""
    uses, shas = body_references(body)

    stale, unread = [], 0
    for sha in shas:
        state = commit_state(owner, repo, sha, head)
        if state == UNREAD:
            unread += 1
        elif state:
            stale.append(
                f"STALE COMMIT `{sha}`: {state}, so the description points at something "
                "this branch does not have"
            )

    # One read for every ref together, since the archive it reads is the same one either way.
    carried = head_carries(owner, repo, head, uses) if uses else set()
    for ref in uses:
        if carried is None:
            unread += 1
        elif ref not in carried:
            stale.append(f"STALE USES `{ref}`: no file at this head carries that ref")

    print(
        f"repo={owner}/{repo} pr={num} head={head[:8]} commits={len(shas)} uses={len(uses)} "
        f"stale={len(stale)} unread={unread}"
    )
    for line in stale:
        print(f"  {line}")
    if stale:
        # Named as the description's problem, since the branch is the ground truth.
        print(
            "status=DESCRIPTION_CONTRADICTS_ITS_BRANCH update the body to what the head tree "
            "carries, since a reference that resolves to nothing is caught by a reviewer or "
            "not at all"
        )
        return 70
    if unread and unread == len(shas) + len(uses):
        # A check that decided nothing prints the same `stale=0` a clean one does.
        print(
            "status=NOTHING_WAS_READ every reference in the description was left undecided "
            "because GitHub did not answer for any of them, so this reports no verdict"
        )
        return 71
    if unread:
        print(f"  NOTE: {unread} reference(s) were left undecided because GitHub did not answer")
    return 0


def utf8_console() -> None:
    """Write the console streams as UTF-8, whatever the host code page is."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def run_status(owner: str, repo: str, a: argparse.Namespace, pr: Node | None = None) -> int:
    """Print the digest and return the verdict's code, both off one payload, read where not given."""
    pr = full_read(owner, repo, a.number) if pr is None else pr
    pr = settle(pr, owner, repo, a.number, follow, backoff)
    print(digest(owner, repo, a.number, pr=pr, grace=a.check_grace, stall=a.check_stall)[0])
    return report_moved(pr, promotion.verdict(pr, report_verdict(pr)))


def run_wait(owner: str, repo: str, a: argparse.Namespace, may_request: bool = True) -> int:
    """Request a review where one is owed, poll until it lands or the timeout, and return the code.

    `may_request` False sends no request whatever is owed, for a caller reading the gate as is.
    The body-less liveness read takes a head refusal for a round, so `polled_past` reads past it.
    A held Copilot request is judged again on a fresh read once the check wait ends. The after-checks
    side asks go after the Copilot poll, so their check wait never holds Copilot's round back. Only
    a Copilot poll hands them the wait's clock to poll on, and a poll's digest then reads afresh.
    """
    # `wait` mutates through the auto-request, so a cross-owner target is refused before the read as well.
    if refused := scope_refusal(owner):
        return refused

    start = time.monotonic()
    pr = gql(Q_LIVE, owner, repo, a.number)
    if not is_open(pr):
        return run_status(owner, repo, a)
    rounds_before = len(reviewer_nodes(pr, "reviews"))
    done, answer, drift = liveness(pr, a.min_rounds)
    full = None
    if done:
        full = gql(Q_FULL, owner, repo, a.number)
    if full is not None and polled_past(full, a.ignore_quota_signal, a.request):
        a.min_rounds = max(a.min_rounds, len(reviewer_nodes(full, "reviews")))
        done = False
    # Read whenever nothing has landed yet, since a pending request with no answer is the shape repo-wide quota exhaustion leaves.
    # The bot id for a fresh request comes from the same traversal.
    history = [] if done or answer or drift else copilot_history(owner, repo)
    snapshot = None if done or drift else (full or gql(Q_FULL, owner, repo, a.number))
    # `--ignore-quota-signal` changes only whether the signal is acted on, not whether the history is read.
    # The history is unfiltered, so a review on an earlier head of this pull request counts as evidence.
    signal = None if a.ignore_quota_signal else quota_signal(history)
    quota_stop = (
        None if not signal or snapshot is None else standing_quota(history, snapshot, a.number)
    )
    stopped = (
        None if a.ignore_quota_signal or answer or snapshot is None else stopping_refusal(snapshot)
    )
    held = (
        snapshot is not None
        and not a.request
        and (not reviewer_requested(pr) or copilot_settled(snapshot))
        and holds(snapshot)
        and (not answer or attested(snapshot) or copilot_settled(snapshot))
    )
    copilot = side.copilot_policy(pr, reviewer_requested(pr))
    retry, watch = "", False
    if snapshot and stopped and not held:
        state, line = transient_state(owner, repo, a.number, snapshot, stopped)
        retry, watch = (line if state == "owed" else ""), state in {"owed", "pending"}
    stopped = None if retry else stopped
    # Request before the first poll, so `wait` makes a review happen rather than only watching for one.
    # Skipped once a round past --min-rounds covers the head, Copilot answered outside a review, or a request is pending.
    recorded: bool | None = None
    final: Node | None = full if done else None
    owed = (
        may_request
        and not done
        and not answer
        and not drift
        and not quota_stop
        and not stopped
        and not held
        and not reviewer_requested(pr)
        and (copilot is None or a.request or copilot.requests())
    )
    read_held = functools.partial(gql, Q_HELD, owner, repo, a.number)
    logged = side.push_log(gh_rest)
    await_green = functools.partial(side.await_green, read_held, start, a, backoff)
    send = functools.partial(gh_graphql, M_COMMENT, subjectId=pr["id"])
    ask = functools.partial(side.ask, read_held, a, send, mutated, may_request and pr, gh_rest)
    asked = ask("on-open")
    waits = owed and side.holds_for_checks(copilot, a.request)
    checks_hold = await_green() if waits else ""
    fresh = gql(Q_LIVE, owner, repo, a.number) if waits and not checks_hold else pr
    late = reviewer_requested(fresh) or any(liveness(fresh, a.min_rounds))
    owed = owed and not checks_hold and not late
    if owed:
        line, recorded = request_copilot_review(
            owner, repo, a.number, pr["id"], copilot_bot_id(history), POLL_DELAYS[0]
        )
        if recorded is False:
            final = gql(Q_FULL, owner, repo, a.number)
            if reviewer_requested(final):
                recorded, final = None, None
            else:
                line += ", and the request recorded nothing on the pull request"
        print(f"auto-request: {line}")
        if retry and recorded is not False:
            print(
                "note: the newest Copilot review is an error refusal whose run log names a "
                f"transient fetch failure, so this is its one re-request: {retry}"
            )
    polls, regrace = False, None
    if checks_hold:
        print(side.checks_note(checks_hold))
    elif recorded is False:
        print(
            "note: the review request returned success and recorded nothing on this pull "
            "request, no pending reviewer and no review-request event, so this wait stops here "
            "rather than polling --timeout out against a request that does not exist."
        )
    elif held and snapshot is not None and not local_cover(snapshot):
        why = (
            "An attestation is published, but a Copilot refusal on this head overrules it."
            if attested(snapshot)
            else "Run attest once a recorded pass covers this head."
        )
        print(
            "note: the review policy hands this head to an attested local pass rather than a "
            "Copilot round, by default on a branch other than the default, and this wait "
            "requests nothing. No attested local pass "
            f"covers this head yet. {why} Pass --request to ask for a round anyway."
        )
    elif held:
        print(
            "note: the review policy covers this head with an attested local pass rather than a "
            "Copilot round, by default on a branch other than the default, and this wait "
            "requests nothing. Pass --request to ask "
            "for a round anyway. An attested head has its checks polled instead, while they can "
            "still move its merge."
        )

        def still_held(polled: Node, registration: bool = False) -> bool:
            """The held poll's test, the grace judged only after the asks, since an ask moves it."""
            return (
                holds(polled)
                and local_cover(polled)
                and not open_on_head(owner, repo, a.number, polled)
                and (
                    held_checks_open(
                        polled,
                        nodes := check_nodes(polled),
                        now := datetime.now(UTC),
                        a.check_grace,
                        a.check_stall,
                        required_for(polled, owner, repo),
                    )
                    or (registration and grace_open(logged(polled), nodes, now) is not None)
                )
            )

        assert snapshot is not None
        last_full = [snapshot]

        def held_read(keep: Callable[[Node], bool] = still_held) -> Node:
            polled = gql(Q_HELD, owner, repo, a.number)
            if keep(polled):
                return polled
            last_full[0] = gql(Q_FULL, owner, repo, a.number)
            return last_full[0]

        polled = backoff(last_full[0], held_read, still_held, start, a.timeout)
        final = polled if polled is last_full[0] else None
        regrace = functools.partial(still_held, registration=True)
    elif stopped and not reviewer_requested(pr):
        print(
            "note: this pull request's newest Copilot review is a refusal naming the account "
            "quota or an error, which is what the weekly rate limit posts, so this wait requests "
            "nothing and stops here. Pass --ignore-quota-signal to request and poll anyway, "
            "once the limit is believed to have reset."
        )
    elif quota_stop and not reviewer_requested(pr):
        # The poll is skipped rather than shortened, since the account quota is not answered by this pull request's silence.
        number, hist_refusal = quota_stop
        print(
            f"note: the reviewer's own most recent activity anywhere in this repository, on "
            f"pull request #{number} at {hist_refusal.get('_at') or 'an unknown time'}, is a "
            "quota-limit refusal with nothing answering it since, so this wait stops here "
            "rather than polling --timeout out against the same account state. Pass "
            "--ignore-quota-signal to poll anyway, once the quota is believed to have reset."
        )
    elif watch:

        def read_live() -> tuple[bool, Node | None, list[str], bool]:
            live = gql(Q_LIVE, owner, repo, a.number)
            fresh = len(reviewer_nodes(live, "reviews")) > rounds_before
            return (*liveness(live, a.min_rounds), fresh)

        backoff((done, answer, drift, False), read_live, lambda s: not any(s), start, a.timeout)
        polls = True
    else:
        polls = True
        live = functools.partial(live_state, owner, repo, a.number, a.min_rounds)
        backoff((done, answer, drift), live, lambda s: not any(s), start, a.timeout)

    sent = ask("after-checks", await_green if polls else None) or asked
    if regrace is not None:
        reread = functools.partial(held_read, regrace)
        polled = backoff(reread() if sent else polled, reread, regrace, start, a.timeout)
        final = polled if polled is last_full[0] else None
    # One payload decides the digest and the exit code together, and the digest also prints at the timeout.
    final = full_read(owner, repo, a.number, None if polls else final)
    poll = functools.partial(backoff, start=start, timeout=a.timeout)
    deadline: float = start + a.timeout
    final = settle(final, owner, repo, a.number, follow, poll, lambda: deadline - time.monotonic())
    if not is_open(final):
        return run_status(owner, repo, a, final)
    now = datetime.now(UTC)
    # Parsed here and handed down so the digest and the exit code share one read of the rollup.
    checks = check_nodes(final)
    stuck = checks_stuck(checks, now, a.check_grace, a.check_stall)
    out, _ = digest(
        owner,
        repo,
        a.number,
        pr=final,
        now=now,
        grace=a.check_grace,
        stall=a.check_stall,
        checks=checks,
    )
    print(out)
    print(f"waited={int(time.monotonic() - start)}s")
    through_holds = functools.partial(exit_holds, final)
    if checks_hold and not reviewed_head(final):
        return through_holds(side.checks_status(checks_hold))
    # A stuck required check decides the code only once the review itself is sound.
    held = held and holds(final)
    covered = held and local_cover(final)
    halted = None if a.ignore_quota_signal else stopping_refusal(final)
    if covered or (not halted and head_review_done(final, a.min_rounds)):
        verdict = promotion.verdict(final, report_verdict(final))
        if verdict == 50 and checks_settling(checks, now, a.check_grace, a.check_stall):
            print(
                "note: a check on this head has not concluded, and this wait returns 50 at once "
                "while the hold above stands, which for a headline is until its acknowledgment "
                "posts or the head moves. Once it is answered, watch the checks with a bounded "
                f"`timeout 1800 gh pr checks {a.number} --repo {owner}/{repo} --watch`, then run "
                "status"
            )
        if verdict:
            return verdict
        opened = covered and open_on_head(owner, repo, a.number, final)
        if opened:
            who = ", ".join(sorted({thread_author(t) or "an unnamed author" for t in opened}))
            print(
                f"status=THREADS_UNRESOLVED an attested local pass covers this head, and "
                f"{len(opened)} unresolved thread(s) opened by {who} hold the merge, which no "
                "check clears: dispose of each one, then wait again"
            )
            return 46
        windows = (now, a.check_grace, a.check_stall, required_for(final, owner, repo))
        if covered and (
            held_checks_open(final, checks, *windows) or grace_open(final, checks, now)
        ):
            print(one_line(pending_line(final, checks, *windows)))
            return 30
        # The rollup carries checks no ruleset requires, and CLEAN proves no gate is outstanding.
        gates = [n.get("name") or "unnamed" for n, _ in stuck if n.get("required")]
        if final.get("mergeStateStatus") == "BLOCKED" and gates:
            print(
                "status=CHECKS_NOT_MERGEABLE the review loop is closed, the merge reads "
                "BLOCKED, and a required check is in a shape waiting does not clear, "
                f"required stuck {', '.join(repr(g) for g in gates)}: read their lines in the "
                "block above, since a starved check wants a re-run, an unposted one its poster, "
                "a gated one its approval or its timer, a long one a judgment, a stale record a "
                "re-run of its job or a new head, and a failed one a fix. It need "
                "not be all that blocks "
                "the merge, because BLOCKED is also worn by a thread or a missing approval"
            )
            return 44
        if covered and (
            unrun := checks_never_ran(
                final, checks, required_for(final, owner, repo, frozenset({"DIRTY", "BEHIND"}))
            )
        ):
            print(
                "status=CHECKS_MISSING an attested local pass covers this head and nothing holds "
                f"the poll, but {one_line(unrun)}. The merge reads "
                f"{final.get('mergeStateStatus')}, so it is not ready to merge"
            )
            return 45
        if note := grace_note(final, checks, now):
            print(one_line(note))
        return 0
    # Every refusal and quota state is 41, the kind named by its status line.
    refusal = refusing_review(final)
    if refusal is None and not a.ignore_quota_signal:
        refusal = stopping_refusal(final)
    refusal = None if held and copilot_settled(final) else refusal
    state, line = transient_state(owner, repo, a.number, final, refusal) if refusal else ("", "")
    if state == "pending" or (state == "owed" and reviewer_requested(final)):
        print(
            "status=PENDING the newest Copilot review is an error refusal whose run log names a "
            "transient fetch failure. Its one re-request is pending with no round by the timeout, "
            f"so run wait again: {line}"
        )
        return through_holds(30)
    if state == "owed" and held:
        print(
            "status=COPILOT_ERROR_TRANSIENT the newest Copilot review is an error refusal whose "
            "run log names a transient fetch failure, which one re-request clears. This wait "
            f"sent none, so pass --request to send it: {line}"
        )
        return through_holds(41)
    if state == "owed":
        refusal = None
    if refusal and quota_refusal(refusal):
        print(
            "status=COPILOT_QUOTA_EXHAUSTED the newest Copilot review declined because the "
            "requesting account has reached its Copilot review quota, printed above under "
            "COPILOT REFUSED THIS ROUND: that is an account-level state, not one this pull "
            "request or a re-request clears, so proceed on the coverage the other reviewers "
            "already gave this pull request rather than waiting on Copilot again"
        )
        return through_holds(41)
    if refusal and (limit := confirmed_quota(owner, repo, refusal)):
        print(
            "status=COPILOT_QUOTA_EXHAUSTED the newest Copilot review on this pull request says "
            "it encountered an error, and the reviewer's own run log names the cause: "
            f"{limit}. Do not re-request until the limit resets, then pass "
            "--ignore-quota-signal, and proceed meanwhile on the coverage the other reviewers "
            "already gave"
        )
        return through_holds(41)
    if refusal and possible_quota(refusal):
        why = {
            "sent": "Its run log names a transient fetch failure, and its one re-request was "
            "sent with no round answering it.",
            "spent": "Its run log names a transient fetch failure, but the round before it was an "
            "error refusal too.",
        }.get(
            state, "Its run log was unread or names neither a rate limit nor a transient failure."
        )
        print(
            "status=COPILOT_ERROR_POSSIBLE_QUOTA the newest Copilot review on this pull request "
            "says it encountered an error and did not review, printed above under COPILOT "
            "REFUSED THIS ROUND, which is the body the weekly rate limit posts. "
            f"{why} Read it as a "
            "possible quota hit: do not re-request, proceed on the coverage the other reviewers "
            "already gave, and hand the state to the maintainer, who can pass "
            "--ignore-quota-signal once the limit is believed to have reset"
        )
        return through_holds(41)
    excluded = refusal is not None and excluded_refusal(refusal)
    if excluded and reviewer_requested(final):
        refusal, excluded = None, False
    if held and (not refusal or excluded):
        why = "Copilot's refusal says every changed file is excluded from its review. " * excluded
        print(
            "status=AWAITING_LOCAL_PASS no Copilot round covers this head and none was requested, "
            f"since the review policy hands it to a local pass, by default off the default branch. {why}Run "
            "the local strict review, record it, push, and run `pr_review.py attest` from the "
            "checkout, or pass --request to ask Copilot for a round instead"
        )
        return through_holds(49)
    if excluded:
        print(
            "status=REVIEW_EXCLUDED_FILES_ONLY the review carrying the head says it reviewed no "
            "file, since every changed file is in Copilot's default review exclusions, printed "
            "above under COPILOT REFUSED THIS ROUND. Re-requesting and splitting the pull request "
            "both clear nothing. Where the review policy hands the head to a local pass, by default "
            "off the default branch, an attested one covers it while no round states partial coverage "
            "and the whole review history is in view, and `wait` without --request reads it. "
            "Otherwise hand it to the maintainer"
        )
        return through_holds(41)
    if refusal:
        print(
            "status=REVIEW_IS_A_REFUSAL the review carrying the head says it did not review, "
            "so it covers nothing and no further review follows it: read the body above, "
            "since a file-count refusal is cleared by splitting the pull request, and "
            "re-requesting this head clears nothing"
        )
        return through_holds(41)
    if answered_outside_review(final):
        print(
            "status=ANSWERED_OUTSIDE_REVIEW no Copilot review covers this head, and the reviewer "
            "answered without reviewing, so read the comment above and decide, since where it "
            "declines or names a limit no review follows and re-requesting does not clear it"
        )
        return through_holds(40)
    if recorded is False:
        print(
            "status=REQUEST_NOT_RECORDED no Copilot review covers this head, and the review "
            "request returned success and added neither a pending reviewer nor a review-request "
            "event. The likely cause is an exhausted Copilot allowance on the requesting account, "
            "which is the maintainer's to restore, so hand it to the maintainer"
        )
        return through_holds(40)
    if reviewer_login_drift(final):
        print(
            "status=REVIEWER_LOGIN_DRIFT no Copilot review covers this head under the login every "
            "query filters on, and the digest notes the login the reviewer now writes as. The "
            f"remedy is a change to the login this script reads, on {HUB}"
        )
        return through_holds(40)
    # Ranked last, being inferred from elsewhere in the repository rather than read here.
    if signal and (standing := standing_quota(history, final, a.number)):
        number, hist_refusal = standing
        print(
            "status=COPILOT_QUOTA_EXHAUSTED_REPO_WIDE this pull request's head carries no "
            f"Copilot review or comment of its own, and the reviewer's own most recent activity "
            f"in this repository, on pull request #{number} at "
            f"{hist_refusal.get('_at') or 'an unknown time'}, was a refusal citing the "
            "account quota limit rather than a review of this head. Proceed on the coverage "
            "the other reviewers already gave this pull request, or pass --ignore-quota-signal "
            "to poll this pull request's own head for the full --timeout"
        )
        return through_holds(41)
    if head_review_done(final, rounds_before):
        rounds = len(reviewer_nodes(final, "reviews"))
        print(
            f"status=PENDING this pull request now has {rounds} rounds, up from "
            f"{rounds_before} when this wait began, and one that landed covers this head, but "
            f"--min-rounds {a.min_rounds} waits for round {a.min_rounds + 1} or later and none "
            "past that position covers the head. N is the `rounds=` a `status` read before "
            "the re-request, so one above it waits for the round after the one the re-request "
            "was for"
        )
        return through_holds(30)
    print("status=PENDING")
    return through_holds(30)


COMMANDS = ("attest", "claims", "cleanup", "comment", "merge", "status", "reply", "wait")
# Each flag listed is refused on a subcommand not owning it, since an ignored flag reads as one that took effect.
# A late row is checked after the `cleanup` and `number` checks, which fixes the first error printed.
# `cleanup` and `merge` check `--checkout` once dispatched, so its row here only defers to them.
FLAG_OWNERS = (
    ("--match", ("reply",), False),
    ("--path", ("reply",), False),
    ("--resolve", ("reply",), False),
    ("--all-identical", ("reply",), False),
    ("--late-reply", ("reply",), False),
    ("--request", ("wait",), False),
    ("--checkout", ("attest", "cleanup", "merge"), False),
    ("--cleanup", ("merge",), False),
    ("--expect-head", ("merge",), False),
    ("--merge-past", ("merge",), False),
    ("--fingerprint", ("comment",), True),
    ("--ack", ("comment",), True),
    ("--body", ("comment", "reply"), True),
    ("--timeout", ("wait",), True),
    ("--min-rounds", ("wait",), True),
    ("--ignore-quota-signal", ("wait",), True),
    ("--check-grace", ("status", "wait"), True),
    ("--check-stall", ("status", "wait"), True),
)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("first", nargs="?")
    for flag in ("--repo", "--checkout", "--min-age-hours", "--expect-head", "--merge-past"):
        pre.add_argument(flag)
    first: str | None = pre.parse_known_args(args)[0].first
    if first in ("cleanup", "merge"):
        sys.modules.setdefault("pr_review", sys.modules[__name__])
        import pr_cleanup
        import pr_merge

        rest = list(args)
        rest.remove(first)
        return (pr_cleanup.main if first == "cleanup" else pr_merge.main)(rest)
    utf8_console()
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=COMMANDS)
    ap.add_argument("number", type=int, nargs="?")
    # No default, because a default names one repository and every run from elsewhere would read that one.
    ap.add_argument(
        "--repo",
        required=True,
        metavar="OWNER/NAME",
        help="the repository the pull request is in, since a pull "
        "request number identifies no repository on its own",
    )
    ap.add_argument("--timeout", type=int, help="wait: seconds (default 45m)")
    ap.add_argument(
        "--pickup-grace",
        type=int,
        default=300,
        help="deprecated compatibility option, accepted but ignored",
    )
    ap.add_argument(
        "--check-grace",
        type=int,
        help="seconds a check may sit queued, or a required status go unposted, "
        f"before either reads as unstarted (default {CHECK_GRACE // 60}m)",
    )
    ap.add_argument(
        "--check-stall",
        type=int,
        help="seconds a check may run before its duration is reported "
        f"(default {CHECK_STALL // 60}m)",
    )
    ap.add_argument(
        "--ignore-quota-signal",
        action="store_true",
        help="wait: request and poll the full --timeout even where the reviewer's own most "
        "recent activity elsewhere in this repository is a quota-limit refusal with nothing "
        "answering it since, or this pull request's newest Copilot review is a quota or "
        "error refusal, pass this once the quota is believed to have reset",
    )
    ap.add_argument(
        "--request",
        action="store_true",
        help="wait: request a Copilot round even on a pull request into a branch other than the "
        "default, which an attested local pass otherwise covers",
    )
    ap.add_argument(
        "--min-rounds",
        type=int,
        metavar="N",
        help="wait: treat the head as covered only once the reviewer's total rounds on this "
        "pull request, the same count `status` prints as `rounds=`, exceed N. Pass the "
        "`rounds=` a prior `status` already read, after re-requesting a review on a head that "
        "already carries one: `reviewed_head` alone would report that earlier round as done "
        "at once, never waiting for the fresh one the re-request was for. N is the count "
        "already seen, not the count to reach: on a pull request reading `rounds=3`, N=3 "
        "waits for the fourth round and N=4 for a fifth (default 0, so any round counts, "
        "unchanged from before this flag existed)",
    )
    # `reply` takes the finding's words, and there is no argument an id fits in.
    ap.add_argument(
        "--match",
        metavar="TEXT",
        help="reply: words from the finding, matched against the thread's opening "
        "comment, and required to select exactly one thread, unresolved but for --late-reply",
    )
    ap.add_argument(
        "--path",
        metavar="FILE",
        help="reply: narrow --match to one file, for a file with several findings",
    )
    ap.add_argument(
        "--all-identical",
        action="store_true",
        help="reply: where --match selects several threads whose opening comments read the "
        "same, a finding posted twice, answer each of them with --body rather than refusing",
    )
    ap.add_argument(
        "--late-reply",
        action="store_true",
        help="reply: match among the resolved threads `status` names under LATE REPLIES",
    )
    ap.add_argument(
        "--body",
        metavar="TEXT",
        help="comment or reply: the answer to post, carrying the fixing commit SHA or "
        "the evidence that disproves the finding",
    )
    ap.add_argument("--fingerprint", help="comment: acknowledge the unplaced set it names")
    ap.add_argument(
        "--ack",
        action="append",
        metavar="KEY=OUTCOME",
        help="comment: record OUTCOME for the item `status` prints KEY beside, repeatable",
    )
    ap.add_argument(
        "--resolve",
        action="store_true",
        help="reply: resolve the thread once the reply is confirmed",
    )
    ap.add_argument(
        "--checkout",
        metavar="DIR",
        help="attest: the checkout holding the pull request's head and its recorded local pass "
        "(default the current directory)",
    )
    ap.add_argument(
        "--cleanup",
        action="store_true",
        help="merge: run `cleanup` on the pull request once its merge is confirmed",
    )
    ap.add_argument(
        "--expect-head",
        metavar="SHA",
        help="merge: refuse unless the pull request's head is this full SHA",
    )
    ap.add_argument(
        "--merge-past", metavar="CHECK", help="merge: with --expect-head, merge though CHECK failed"
    )
    a = ap.parse_args(args)

    def refuse_foreign(late: bool) -> None:
        for flag, owners, row_late in FLAG_OWNERS:
            value: object = getattr(a, flag.removeprefix("--").replace("-", "_"))
            if (
                row_late is late
                and a.cmd not in owners
                and value is not None
                and value is not False
            ):
                ap.error(
                    f"{flag} belongs to {' or '.join(f'`{o}`' for o in owners)}, not `{a.cmd}`"
                )

    refuse_foreign(late=False)
    if a.cmd in ("cleanup", "merge"):
        ap.error(f"`{a.cmd}` takes its arguments after it, as `{a.cmd} NUMBER --repo OWNER/NAME`")
    if a.number is None:
        ap.error("the following arguments are required: number")
    refuse_foreign(late=True)
    if a.late_reply and a.resolve:
        ap.error("--late-reply selects a thread already resolved, so it takes no --resolve")
    a.timeout = 2700 if a.timeout is None else a.timeout
    a.min_rounds = 0 if a.min_rounds is None else a.min_rounds
    a.check_grace = CHECK_GRACE if a.check_grace is None else a.check_grace
    a.check_stall = CHECK_STALL if a.check_stall is None else a.check_stall
    required = ["--body"] + (["--match"] if a.cmd == "reply" else [])
    if a.cmd in ("comment", "reply"):
        values = {"--body": a.body, "--match": a.match}
        for flag in required:
            if not (values[flag] or "").strip():
                ap.error(
                    f"{a.cmd} requires a non-empty {flag}, since an empty answer records nothing"
                )
    # None of these four takes a negative value, and a negative check threshold reports every check stuck.
    for name in ("pickup_grace", "min_rounds", "check_grace", "check_stall"):
        if getattr(a, name) < 0:
            ap.error(f"--{name.replace('_', '-')} cannot be negative")
    # The two thresholds mean opposite things and the readings invert if the order does.
    if a.check_grace >= a.check_stall:
        ap.error(
            "--check-grace must be less than --check-stall, since a queued check is "
            f"judged sooner than a running one (got {a.check_grace} and {a.check_stall})"
        )
    # A bare name is the near-miss a required argument still admits, and unpacking it raises a
    # ValueError traceback rather than saying which half is missing.
    target: str = a.repo
    owner, _, repo = target.partition("/")
    if not owner or not repo or "/" in repo:
        ap.error(f"--repo takes OWNER/NAME, not {target!r}")

    if a.cmd == "claims":
        return check_claims(owner, repo, a.number)

    if a.cmd == "attest":
        return attest(owner, repo, a.number, a.checkout or ".")

    if a.cmd == "comment":
        marker = f"\n\n{ACK_MARKER.format(a.fingerprint)}" if a.fingerprint else ""
        # An acknowledgment the gate would not count posts nothing, rather than reading as answered.
        if (a.fingerprint or a.ack) and not has_prose(a.body):
            return not_written("ACK_REFUSED", "the body holds no prose outside code", 69)
        if a.ack:
            acks, why = ack_lines(full_read(owner, repo, a.number), a.ack)
            if not acks:
                return not_written("ACK_REFUSED", why, 69)
            marker += "\n\n" + "\n".join(acks)
        return comment_on_pr(owner, repo, a.number, a.body.strip() + marker)

    if a.cmd == "status":
        return run_status(owner, repo, a)

    if a.cmd == "reply":
        only: tuple[str | None, bool, bool, bool] = (
            a.path,
            a.resolve,
            a.all_identical,
            a.late_reply,
        )
        return reply_to_thread(owner, repo, a.number, a.match, a.body, *only)

    return run_wait(owner, repo, a)


if __name__ == "__main__":
    interrupt.exit_with(interrupt.run("pr_review.py", main))
