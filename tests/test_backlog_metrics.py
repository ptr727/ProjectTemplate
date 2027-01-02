#!/usr/bin/env python3
"""Exercise backlog_metrics.py's counting, rendering, and refusals on constructed fixtures.

No case starts the real `gh`. The counting and rendering functions take parsed lists, and the
cases that reach `run_gh` replace the subprocess call. The one exception, `InterruptTests`, runs
the script as a process with a `gh` stub ahead on PATH. The fixtures are invented names and counts.

Run as `uv run --no-project --with-requirements tests/requirements.txt python
tests/test_backlog_metrics.py`, or under the same command with `-m unittest discover -s tests`.
The script imports the review gate's Markdown readers, so it needs those requirements.
"""

import base64
import contextlib
import datetime
import functools
import importlib.metadata
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import tomllib
import typing
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import backlog_metrics as bm
import gh_graphql
import pr_review_checks
import pr_review_copilot
import pr_review_rounds
from test_pre_commit_hook import WAIT_SECONDS, assert_group_ended, end_group, wait_until_started


def issue(*labels: str) -> dict[str, object]:
    return {"number": 1, "labels": [{"name": label} for label in labels]}


DEFAULT_POLICY = SCRIPTS.parent / "spec" / "agent-policy.default.json"


def policy_text(**triggers: str) -> str:
    """The hub default policy as JSON text, each named bot's trigger replaced."""
    data: dict[str, Any] = json.loads(DEFAULT_POLICY.read_text(encoding="utf-8"))
    for bot, trigger in triggers.items():
        data["review"]["bots"][bot]["trigger"] = trigger
    return json.dumps(data)


def metrics(**overrides: object) -> bm.RepoMetrics:
    fields: dict[str, object] = {
        "name": "alpha",
        "opened": 4,
        "closed": 2,
        "handoffs_created": 1,
        "open_now": 6,
        "open_by_label": {label: 0 for label in bm.LABELS},
        "merged": 2,
        "runs": 10,
        "review_runs": 3,
    }
    fields.update(overrides)
    return bm.RepoMetrics(**fields)  # type: ignore[arg-type]


class CountingTests(unittest.TestCase):
    def test_handoff_issues_are_excluded_from_opened_and_counted_apart(self) -> None:
        opened = [issue("bug"), issue("handoff"), issue(), issue("handoff", "decision")]
        result = bm.compute_metrics("alpha", opened, [], [], [], [])
        self.assertEqual(result.opened, 2)
        self.assertEqual(result.handoffs_created, 2)

    def test_closed_and_open_now_exclude_handoff(self) -> None:
        closed = [issue("handoff"), issue("bug"), issue("bug")]
        open_now = [issue("handoff"), issue("prose")]
        result = bm.compute_metrics("alpha", [], closed, open_now, [], [])
        self.assertEqual(result.closed, 2)
        self.assertEqual(result.open_now, 1)

    def test_multi_label_issue_counts_under_each_label(self) -> None:
        open_now = [issue("bug", "script"), issue("bug"), issue("other"), issue("handoff", "bug")]
        result = bm.compute_metrics("alpha", [], [], open_now, [], [])
        self.assertEqual(result.open_by_label["bug"], 2)
        self.assertEqual(result.open_by_label["script"], 1)
        self.assertEqual(result.open_by_label["prose"], 0)
        self.assertEqual(list(result.open_by_label)[: len(bm.LABELS)], list(bm.LABELS))

    def test_a_label_outside_the_named_set_is_counted_after_it(self) -> None:
        open_now = [issue("comments"), issue("agents", "bug"), issue("handoff", "skills")]
        result = bm.compute_metrics("alpha", [], [], open_now, [], [])
        self.assertEqual(list(result.open_by_label)[len(bm.LABELS) :], ["agents", "comments"])
        self.assertEqual(result.open_by_label["comments"], 1)
        self.assertEqual(result.open_by_label["pre-existing"], 0)
        self.assertNotIn("skills", result.open_by_label)
        line = bm.label_line(result)
        self.assertIn("pre-existing 0", line)
        self.assertTrue(line.endswith("agents 1, comments 1"))

    def test_review_runs_match_the_workflow_name_exactly(self) -> None:
        runs = [
            {"name": "Running Copilot Code Review"},
            {"name": "Running Copilot Code Review "},
            {"name": "running copilot code review"},
            {"name": "Validate"},
        ]
        result = bm.compute_metrics("alpha", [], [], [], [{"number": 1}], runs)
        self.assertEqual(result.runs, 4)
        self.assertEqual(result.review_runs, 1)
        self.assertEqual(result.merged, 1)

    def test_a_full_list_marks_the_result_truncated(self) -> None:
        full = [issue()] * bm.LIST_LIMIT
        self.assertTrue(bm.compute_metrics("alpha", full, [], [], [], []).truncated)
        self.assertFalse(bm.compute_metrics("alpha", [issue()], [], [], [], []).truncated)

    def test_each_cut_list_is_named_beside_the_flag(self) -> None:
        full = [issue()] * bm.LIST_LIMIT
        result = bm.compute_metrics("alpha", [], full, [issue()], [], full)
        self.assertEqual(result.truncated_lists, ("issues_closed", "workflow_runs"))
        self.assertTrue(result.truncated)
        self.assertEqual(bm.compute_metrics("alpha", [], [], [], [], []).truncated_lists, ())

    def test_a_ratio_has_one_decimal_and_na_without_a_merge(self) -> None:
        self.assertEqual(bm.ratio_text(bm.ratio(7, 2)), "3.5")
        self.assertEqual(bm.ratio_text(bm.ratio(1, 3)), "0.3")
        self.assertEqual(bm.ratio_text(bm.ratio(0, 4)), "0.0")
        self.assertEqual(bm.ratio_text(bm.ratio(5, 0)), "n/a")
        self.assertIsNone(bm.ratio(5, 0))

    def test_the_mean_of_rounds_is_a_ratio_with_no_helper_of_its_own(self) -> None:
        stats = {"copilot": bm.BotStats(rounds=[1, 2]), "qodo": bm.BotStats()}
        row = bm.review_bot_rows([bm.ReviewMetrics(name="alpha", bots=stats)])
        index = bm.REVIEW_BOT_HEADERS.index("Rounds per reviewed PR (mean)")
        self.assertEqual([r[index] for r in row], ["1.5", "n/a"])


class BillingTests(unittest.TestCase):
    USAGE: typing.ClassVar[dict[str, object]] = {
        "usageItems": [
            {
                "product": "actions",
                "unitType": "Minutes",
                "repositoryName": "alpha",
                "quantity": 10,
            },
            {
                "product": "actions",
                "unitType": "Minutes",
                "repositoryName": "alpha",
                "quantity": 5.5,
            },
            {"product": "actions", "unitType": "Minutes", "repositoryName": "beta", "quantity": 2},
            {
                "product": "actions",
                "unitType": "GigabyteHours",
                "repositoryName": "beta",
                "quantity": 99,
            },
            {"product": "copilot", "unitType": "Requests", "grossAmount": 1.25},
            {"product": "copilot", "unitType": "Requests", "grossAmount": 0.5},
            {"product": "packages", "unitType": "Minutes", "repositoryName": "beta", "quantity": 7},
        ]
    }

    def test_actions_minutes_sum_per_repository(self) -> None:
        self.assertEqual(bm.sum_actions_minutes(self.USAGE), {"alpha": 15.5, "beta": 2.0})

    def test_copilot_gross_sums_only_copilot(self) -> None:
        self.assertEqual(bm.sum_copilot_gross(self.USAGE), 1.75)

    def test_unavailable_billing_is_one_line_and_no_zero(self) -> None:
        lines = bm.billing_lines("2026-01", ["alpha"], None, "403")
        self.assertEqual(len(lines), 1)
        self.assertIn("unavailable", lines[0])
        self.assertNotIn("0.00", lines[0])

    def test_available_billing_lists_each_repository(self) -> None:
        lines = bm.billing_lines("2026-01", ["alpha", "gamma"], self.USAGE, "")
        self.assertIn("alpha 15.5", lines[0])
        self.assertIn("gamma 0.0", lines[0])
        self.assertIn("1.75", lines[1])


class RenderingTests(unittest.TestCase):
    START = datetime.date(2026, 1, 1)
    END = datetime.date(2026, 1, 8)

    def fixtures(self) -> list[bm.RepoMetrics]:
        return [metrics(), metrics(name="beta", opened=3, merged=0, runs=5, review_runs=1)]

    def test_totals_row_sums_and_recomputes_the_ratio(self) -> None:
        total = bm.table_rows(self.fixtures())[-1]
        self.assertEqual(total[0], "Total")
        self.assertEqual(total[1], "7")
        self.assertEqual(total[6], "3.5")
        self.assertEqual(total[7], "15")
        self.assertEqual(total[9], "2.0")

    def test_markdown_has_dates_once_units_and_label_lines(self) -> None:
        text = bm.render_markdown(self.START, self.END, self.fixtures(), ["Billing line"])
        self.assertEqual(text.count("2026-01-01"), 1)
        self.assertIn("2026-01-08", text)
        self.assertIn("Issues opened per merged PR (ratio)", text)
        self.assertIn("Copilot review runs per merged PR (ratio)", text)
        self.assertIn("| alpha | 4 | 2 | 1 | 6 | 2 | 2.0 | 10 | 3 | 1.5 |", text)
        self.assertIn("| beta | 3 | 2 | 1 | 6 | 0 | n/a | 5 | 1 | n/a |", text)
        self.assertIn("alpha, open issues by label (count): pre-existing 0", text)
        self.assertIn("- Billing line", text)

    def test_markdown_links_each_repository_and_each_issue_and_pr_count(self) -> None:
        linked = metrics(url="https://github.com/o/alpha")
        text = bm.render_markdown(self.START, self.END, [linked], [])
        row = next(line for line in text.splitlines() if line.startswith("| [alpha]"))
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        self.assertEqual(cells[0], "[alpha](https://github.com/o/alpha)")
        issues = "https://github.com/o/alpha/issues?q=is%3Aissue%20"
        self.assertEqual(
            cells[1], f"[4]({issues}created%3A2026-01-01..2026-01-08%20-label%3Ahandoff)"
        )
        self.assertEqual(
            cells[2],
            f"[2]({issues}is%3Aclosed%20closed%3A2026-01-01..2026-01-08%20-label%3Ahandoff)",
        )
        self.assertEqual(
            cells[3], f"[1]({issues}created%3A2026-01-01..2026-01-08%20label%3Ahandoff)"
        )
        self.assertEqual(cells[4], f"[6]({issues}is%3Aopen%20-label%3Ahandoff)")
        self.assertEqual(
            cells[5],
            "[2](https://github.com/o/alpha/pulls"
            "?q=is%3Apr%20is%3Amerged%20merged%3A2026-01-01..2026-01-08)",
        )
        self.assertEqual(cells[6:], ["2.0", "10", "3", "1.5"])
        self.assertIn("| Total | 4 | 2 | 1 | 6 | 2 |", text)

    def test_markdown_links_the_repository_in_each_review_table(self) -> None:
        result = bm.ReviewMetrics(name="alpha", bots={"copilot": bm.BotStats()})
        linked = metrics(url="https://github.com/o/alpha")
        text = bm.render_markdown(self.START, self.END, [linked], [], [result])
        self.assertEqual(text.count("| [alpha](https://github.com/o/alpha) |"), 3)

    def test_json_carries_the_figures_with_each_item_linked(self) -> None:
        item = {"number": 7, "title": "A title", "url": "https://github.com/o/alpha/issues/7"}
        repo = bm.compute_metrics(
            "alpha",
            [{**item, "labels": [{"name": "bug"}]}, {**issue(bm.HANDOFF_LABEL), "url": "h"}],
            [],
            [{**item, "labels": [{"name": "bug"}]}],
            [{"number": 9, "title": "A change", "url": "https://github.com/o/alpha/pull/9"}],
            [
                {"databaseId": 11, "name": bm.REVIEW_WORKFLOW, "url": "r11"},
                {"databaseId": 12, "name": "Build", "url": "r12"},
            ],
            "https://github.com/o/alpha",
        )
        figures = bm.billing_data("2026-01", ["alpha"], {"usageItems": []}, "")
        result = bm.ReviewMetrics(name="alpha", bots={"copilot": bm.BotStats(rounds=[1, 3])})
        doc: dict[str, Any] = json.loads(
            bm.render_json(self.START, self.END, [repo], ["Billing line"], [result], figures)
        )
        self.assertEqual(
            list(doc),
            ["schema", "start", "end", "totals", "billing", "notes", "repositories"],
        )
        self.assertEqual((doc["schema"], doc["start"], doc["end"]), (1, "2026-01-01", "2026-01-08"))
        self.assertEqual(
            doc["totals"],
            {
                "issues_opened": 1,
                "issues_closed": 0,
                "handoffs_created": 1,
                "issues_open": 1,
                "prs_merged": 1,
                "issues_opened_per_merged_pr": 1.0,
                "workflow_runs": 2,
                "copilot_review_runs": 1,
                "copilot_review_runs_per_merged_pr": 1.0,
            },
        )
        self.assertEqual(
            doc["billing"],
            {
                "month": "2026-01",
                "error": None,
                "actions_minutes": {"alpha": 0.0},
                "copilot_gross_usd": 0.0,
            },
        )
        self.assertEqual(doc["notes"], ["Billing line"])
        [entry] = doc["repositories"]
        self.assertEqual(entry["name"], "alpha")
        self.assertEqual(entry["html_url"], "https://github.com/o/alpha")
        self.assertEqual({k: entry[k] for k in doc["totals"]}, doc["totals"])
        self.assertEqual(entry["open_issues_by_label"]["bug"], 1)
        self.assertFalse(entry["truncated"])
        self.assertEqual((entry["truncated_lists"], entry["attention"]), ([], None))
        linked = {"number": 7, "title": "A title", "html_url": item["url"], "labels": ["bug"]}
        self.assertEqual(entry["items"]["issues_opened"], [linked])
        self.assertEqual(entry["items"]["issues_open"], [linked])
        self.assertEqual(entry["items"]["issues_closed"], [])
        self.assertEqual(
            entry["items"]["handoffs_created"],
            [{"number": 1, "title": "", "html_url": "h", "labels": [bm.HANDOFF_LABEL]}],
        )
        self.assertEqual(
            entry["items"]["prs_merged"],
            [{"number": 9, "title": "A change", "html_url": "https://github.com/o/alpha/pull/9"}],
        )
        self.assertEqual(
            [run["html_url"] for run in entry["items"]["workflow_runs"]], ["r11", "r12"]
        )
        self.assertEqual(
            entry["items"]["copilot_review_runs"],
            [{"id": 11, "name": bm.REVIEW_WORKFLOW, "html_url": "r11"}],
        )
        self.assertEqual(
            list(entry),
            ["name", "html_url", *doc["totals"], "open_issues_by_label", "truncated"]
            + ["truncated_lists", "attention", "items", "review"],
        )
        review = entry["review"]
        self.assertEqual(
            list(review),
            [
                "merged_prs_read",
                "promotion_prs_excluded",
                "commits_per_merged_pr",
                "local_findings",
                "local_attestations_unknown",
                "failing_heads",
                "failing_heads_after_clean_local_review",
                "policy_branch",
                "policy_error",
                "policy_history_error",
                "policy_changes",
                "truncated",
                "bots",
            ],
        )
        self.assertEqual(
            list(review["bots"]["copilot"]),
            [
                "policy_trigger",
                "policy_from_default",
                "requests_by_automation",
                "requests_by_user",
                "automatic_rounds",
                "explicit_rounds",
                "unclassified_rounds",
                "rounds_per_reviewed_pr_mean",
                "rounds_per_reviewed_pr_max",
                "threaded_findings",
                "findings_missed_by_local_review",
                "findings_on_green_heads",
            ],
        )
        self.assertEqual(review["merged_prs_read"], 0)
        self.assertIsNone(review["commits_per_merged_pr"])
        copilot = review["bots"]["copilot"]
        self.assertEqual(
            (copilot["rounds_per_reviewed_pr_mean"], copilot["rounds_per_reviewed_pr_max"]),
            (2.0, 3),
        )
        self.assertIsNone(copilot["automatic_rounds"])
        self.assertIsNone(copilot["policy_trigger"])

    def test_json_states_a_default_trigger_bare_with_a_flag(self) -> None:
        policy = {"copilot": "auto", "qodo": "manual"}
        bots = {"copilot": bm.BotStats(), "qodo": bm.BotStats(), "coderabbit": bm.BotStats()}
        for from_default in (True, False):
            result = bm.ReviewMetrics(
                name="alpha", policy=policy, policy_from_default=from_default, bots=bots
            )
            self.assertEqual(
                [
                    (b["policy_trigger"], b["policy_from_default"])
                    for b in bm.review_data(result)["bots"].values()
                ],
                [("auto", from_default), ("manual", from_default), (None, None)],
            )
            shown = [row[2] for row in bm.review_bot_rows([result])]
            mark = " (default)" if from_default else ""
            self.assertEqual(shown, [f"auto{mark}", f"manual{mark}", "n/a"])
        failed = bm.ReviewMetrics(name="alpha", policy=policy, policy_error="x", bots=bots)
        self.assertEqual(
            {b["policy_from_default"] for b in bm.review_data(failed)["bots"].values()}, {None}
        )

    def test_json_billing_is_null_where_billing_failed(self) -> None:
        figures = bm.billing_data("2026-01", ["alpha"], None, "denied")
        self.assertEqual(
            figures,
            {
                "month": "2026-01",
                "error": "denied",
                "actions_minutes": None,
                "copilot_gross_usd": None,
            },
        )

    def test_truncation_note_names_the_repository(self) -> None:
        text = bm.render_markdown(self.START, self.END, [metrics(truncated=True)], [])
        self.assertIn("alpha: a list reached", text)

    def test_window_start_subtracts_days(self) -> None:
        self.assertEqual(bm.window_start(self.END, 7), self.START)


class RunGhTests(unittest.TestCase):
    def test_returns_parsed_json(self) -> None:
        with unittest.mock.patch.object(bm, "run_subprocess", return_value=(0, '[{"a": 1}]', "")):
            self.assertEqual(bm.run_gh(["x"]), [{"a": 1}])

    def test_a_read_runs_on_github_com_whatever_host_was_exported(self) -> None:
        answered = subprocess.CompletedProcess(["gh"], 0, "[]", "")
        with (
            unittest.mock.patch.dict(os.environ, {"GH_HOST": "ghe.example.invalid"}),
            unittest.mock.patch.object(
                gh_graphql, "run_with_deadline", return_value=answered
            ) as run,
        ):
            self.assertEqual(bm.run_gh(["api", "repos/acme/widget/issues"]), [])
        self.assertEqual(run.call_args.kwargs["env"]["GH_HOST"], "github.com")

    def test_non_zero_exit_raises_with_stderr(self) -> None:
        with (
            unittest.mock.patch.object(bm, "run_subprocess", return_value=(1, "", "boom")),
            self.assertRaisesRegex(bm.GhError, "boom"),
        ):
            bm.run_gh(["x"])

    def test_a_transport_reset_is_read_again(self) -> None:
        reset = (1, "", "stream error: stream ID 1; CANCEL; received from peer")
        with (
            unittest.mock.patch.object(
                bm, "run_subprocess", side_effect=[reset, (0, "[1]", "")]
            ) as run,
            unittest.mock.patch("time.sleep") as sleep,
        ):
            self.assertEqual(bm.run_gh(["x"]), [1])
        self.assertEqual((run.call_count, sleep.call_count), (2, 1))

    def test_non_json_output_raises(self) -> None:
        with (
            unittest.mock.patch.object(bm, "run_subprocess", return_value=(0, "not json", "")),
            self.assertRaisesRegex(bm.GhError, "no JSON"),
        ):
            bm.run_gh(["x"])

    def test_a_missing_binary_raises(self) -> None:
        with (
            unittest.mock.patch.object(
                bm, "run_subprocess", side_effect=gh_graphql.GraphQLError("could not run gh")
            ),
            self.assertRaisesRegex(bm.GhError, "could not run"),
        ):
            bm.run_gh(["x"])

    def test_billing_failure_degrades_to_none(self) -> None:
        with unittest.mock.patch.object(bm, "run_gh", side_effect=bm.GhError("denied")):
            usage, error = bm.fetch_billing("o", datetime.date(2026, 3, 2))
        self.assertIsNone(usage)
        self.assertIn("denied", error)

    def test_billing_path_zero_pads_the_month(self) -> None:
        with unittest.mock.patch.object(bm, "run_gh", return_value={}) as run:
            bm.fetch_billing("o", datetime.date(2026, 3, 2))
        run.assert_called_once_with(["api", "/users/o/settings/billing/usage?year=2026&month=03"])


class CollectTests(unittest.TestCase):
    def test_each_call_carries_its_repo_filter_and_limit(self) -> None:
        with unittest.mock.patch.object(bm, "run_gh", return_value=[]) as run:
            bm.collect("o", "alpha", datetime.date(2026, 1, 1))
        calls: list[list[str]] = [call.args[0] for call in run.call_args_list]
        joined = [" ".join(args) for args in calls]
        self.assertEqual(len(calls), 5)
        for args in calls:
            self.assertIn("o/alpha", args)
            self.assertIn("1000", args)
        self.assertTrue(any("--state all" in t and "created:>=2026-01-01" in t for t in joined))
        self.assertTrue(
            any("--state closed --limit 1000 --search closed:>=2026-01-01" in t for t in joined)
        )
        self.assertTrue(
            any("--state merged --search merged:>=2026-01-01" in text for text in joined)
        )
        self.assertTrue(any("--created >=2026-01-01" in text for text in joined))
        self.assertTrue(any("--state open" in text and "--search" not in text for text in joined))
        issue_fields = [t for t in joined if t.startswith("issue list")]
        self.assertEqual(len(issue_fields), 3)
        self.assertTrue(all(t.endswith("--json number,title,url,labels") for t in issue_fields))
        self.assertTrue(
            any(t.startswith("pr list") and t.endswith("--json number,title,url") for t in joined)
        )
        self.assertTrue(any(text.endswith("--json databaseId,name,url") for text in joined))


COPILOT = bm.BOT_LOGINS["copilot"]
RABBIT = bm.BOT_LOGINS["coderabbit"]
QODO = bm.BOT_LOGINS["qodo"]
REFUSED = (
    "Copilot was unable to review this pull request because the user who requested the "
    "review has reached their quota limit."
)
QODO_COMMENT = "<h3>Code Review by Qodo</h3>\nOne finding."
SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def comment(
    body: str,
    association: str = "OWNER",
    minimized: bool = False,
    login: str = "p",
    kind: str = "User",
    at: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    return {
        "createdAt": at,
        "body": body,
        "authorAssociation": association,
        "isMinimized": minimized,
        "author": {"login": login, "__typename": kind},
    }


def marker(head: str, findings: str, base: str = "develop") -> str:
    return f"<!-- fleet-local-review: head={head} base={base} findings={findings} -->"


def attest(head: str, findings: str) -> dict[str, object]:
    return comment(marker(head, findings))


def commit(oid: str, state: str | None = None, at: str = "") -> dict[str, object]:
    rollup = {"state": state} if state else None
    return {"commit": {"oid": oid, "statusCheckRollup": rollup, "committedDate": at}}


def thread(login: str, head: str) -> dict[str, object]:
    first = {"author": {"login": login}, "originalCommit": {"oid": head}}
    return {"comments": {"nodes": [first]}}


def pr_payload(**parts: object) -> dict[str, object]:
    base: dict[str, object] = {
        "number": 1,
        "headRefName": parts.pop("head", "feature/x"),
        "baseRefName": "develop",
    }
    for key in ("commits", "reviews", "reviewThreads", "comments", "timelineItems"):
        base[key] = {"pageInfo": {"hasNextPage": False}, "nodes": parts.get(key, [])}
    return base


def requested(actor_type: str, login: str) -> dict[str, object]:
    return {
        "actor": {"login": "x", "__typename": actor_type},
        "requestedReviewer": {"login": login},
    }


class ReviewTests(unittest.TestCase):
    def tally(self, **parts: object) -> bm.ReviewMetrics:
        result = bm.ReviewMetrics(name="alpha")
        for bot in bm.BOT_LOGINS:
            result.bots[bot] = bm.BotStats()
        bm.review_pr(pr_payload(**parts), result, "main")
        return result

    def test_logins_come_from_the_adapter_files(self) -> None:
        self.assertEqual(
            set(bm.BOT_LOGINS.values()),
            {"copilot-pull-request-reviewer", "coderabbitai", "qodo-free-for-open-source-projects"},
        )

    def test_logins_are_the_gates_vocabulary_logins_with_no_local_reader(self) -> None:
        for name, login in bm.BOT_LOGINS.items():
            self.assertIs(login, pr_review_copilot.VOCABULARIES[name]["login"])

    def test_rounds_count_distinct_heads_per_bot_and_commits_are_counted(self) -> None:
        reviews = [
            {"author": {"login": COPILOT}, "commit": {"oid": SHA_A}},
            {"author": {"login": COPILOT}, "commit": {"oid": SHA_A}},
            {"author": {"login": COPILOT}, "commit": {"oid": SHA_B}},
            {"author": {"login": RABBIT}, "commit": {"oid": SHA_A}},
        ]
        result = self.tally(commits=[commit(SHA_A), commit(SHA_B)], reviews=reviews)
        self.assertEqual(result.commits, 2)
        self.assertEqual(result.bots["copilot"].rounds, [2])
        self.assertEqual(result.bots["coderabbit"].rounds, [1])
        self.assertEqual(result.bots["qodo"].rounds, [])

    def test_promotion_prs_are_excluded(self) -> None:
        result = bm.ReviewMetrics(name="alpha")
        promo = pr_payload(head="develop", commits=[commit(SHA_A)])
        promo["baseRefName"] = "main"
        bm.review_pr(promo, result, "main")
        bm.review_pr(pr_payload(head="develop", commits=[commit(SHA_A)]), result, "main")
        self.assertEqual((result.prs, result.promotions_skipped, result.commits), (1, 1, 1))

    def test_requests_split_by_actor_type_and_follow_the_gates_ask_rule(self) -> None:
        comments = [
            comment(f"@{RABBIT} review"),
            comment(f"@{RABBIT} full review", login="b", kind="Bot"),
            comment(f"@{RABBIT} review", association="NONE"),
            comment(f"@{RABBIT} review", minimized=True),
            comment(f"text\n@{RABBIT} review"),
            comment(f"@{RABBIT} reviewing"),
            comment("/review", kind="Bot"),
            comment("hello\n/review"),
            comment(" /review\n"),
        ]
        events = [requested("Bot", COPILOT), requested("User", COPILOT)]
        result = self.tally(comments=comments, timelineItems=events)
        self.assertEqual(result.bots["copilot"].requests_by_automation, 1)
        self.assertEqual(result.bots["copilot"].requests_by_user, 1)
        self.assertEqual(result.bots["coderabbit"].requests_by_user, 2)
        self.assertEqual(result.bots["coderabbit"].requests_by_automation, 0)
        self.assertEqual(result.bots["qodo"].requests_by_user, 2)
        self.assertEqual(result.bots["qodo"].requests_by_automation, 0)

    def test_each_reviewed_head_is_explicit_automatic_or_unclassified(self) -> None:
        def review(login: str, head: str, at: str) -> dict[str, object]:
            return {"author": {"login": login}, "commit": {"oid": head}, "submittedAt": at}

        result = self.tally(
            commits=[
                commit(SHA_A, at="2026-01-01T01:00:00Z"),
                commit(SHA_B, at="2026-01-01T04:00:00Z"),
                commit(SHA_C),
            ],
            reviews=[
                review(RABBIT, SHA_A, "2026-01-01T03:00:00Z"),
                review(RABBIT, SHA_B, "2026-01-01T05:00:00Z"),
                review(RABBIT, SHA_C, "2026-01-01T06:00:00Z"),
                review(QODO, SHA_A, "2026-01-01T03:00:00Z"),
            ],
            comments=[
                comment(f"@{RABBIT} review", at="2026-01-01T02:00:00Z"),
                comment("/review", at="2026-01-01T02:00:00Z"),
            ],
        )
        rabbit = result.bots["coderabbit"]
        self.assertEqual(
            (rabbit.explicit_rounds, rabbit.automatic_rounds, rabbit.unclassified_rounds), (1, 1, 1)
        )
        qodo = result.bots["qodo"]
        self.assertEqual(
            (qodo.explicit_rounds, qodo.automatic_rounds, qodo.unclassified_rounds), (0, 0, 0)
        )

    def test_a_refused_review_is_no_round_and_no_reviewed_head(self) -> None:
        def review(head: str, body: str, at: str) -> dict[str, object]:
            return {
                "author": {"login": RABBIT},
                "commit": {"oid": head},
                "body": body,
                "submittedAt": at,
            }

        result = self.tally(
            commits=[commit(SHA_A, at="2026-01-01T01:00:00Z"), commit(SHA_B)],
            reviews=[
                review(SHA_A, "Looks fine.", "2026-01-01T03:00:00Z"),
                review(SHA_B, REFUSED, "2026-01-01T04:00:00Z"),
                {**review(SHA_C, "Looks fine.", "2026-01-01T04:00:00Z"), "commit": None},
            ],
        )
        rabbit = result.bots["coderabbit"]
        self.assertEqual(rabbit.rounds, [1])
        self.assertEqual(
            (rabbit.explicit_rounds, rabbit.automatic_rounds, rabbit.unclassified_rounds), (0, 1, 0)
        )

    def test_reviewed_heads_are_the_gates_one_definition(self) -> None:
        """The report's rounds and the gate's round count read one filter, so neither drifts alone.

        The case holds a counted review, a refusal, and a review naming no commit. Replacing the
        shared reader then moves both readings together, which a local copy of the filter would not.
        """
        reviews = [
            {"author": {"login": RABBIT}, "commit": {"oid": SHA_A}, "body": "Looks fine."},
            {"author": {"login": RABBIT}, "commit": {"oid": SHA_B}, "body": REFUSED},
            {"author": {"login": RABBIT}, "commit": None, "body": "Looks fine."},
        ]
        parts = {"commits": [commit(SHA_A), commit(SHA_B)], "reviews": reviews}
        gate = pr_review_rounds.reviewed_heads(pr_payload(**parts), RABBIT)
        self.assertEqual(gate, 1)
        self.assertEqual(self.tally(**parts).bots["coderabbit"].rounds, [gate])
        stub = {SHA_A, SHA_B, SHA_C}
        with unittest.mock.patch.object(pr_review_rounds, "reviewed_oids", return_value=stub):
            self.assertEqual(pr_review_rounds.reviewed_heads(pr_payload(**parts), RABBIT), 3)
            self.assertEqual(self.tally(**parts).bots["coderabbit"].rounds, [3])

    def test_a_review_request_event_times_a_round_as_explicit(self) -> None:
        review = {
            "author": {"login": RABBIT},
            "commit": {"oid": SHA_A},
            "submittedAt": "2026-01-01T03:00:00Z",
        }
        event = {**requested("User", RABBIT), "createdAt": "2026-01-01T02:00:00Z"}
        result = self.tally(
            commits=[commit(SHA_A, at="2026-01-01T01:00:00Z")],
            reviews=[review],
            timelineItems=[event],
        )
        rabbit = result.bots["coderabbit"]
        self.assertEqual((rabbit.explicit_rounds, rabbit.automatic_rounds), (1, 0))
        self.assertEqual(rabbit.requests_by_user, 1)

    def test_times_with_an_offset_are_ordered_in_utc(self) -> None:
        def review(at: str) -> dict[str, object]:
            return {"author": {"login": RABBIT}, "commit": {"oid": SHA_A}, "submittedAt": at}

        early_ask = {**comment(f"@{RABBIT} review"), "createdAt": "2026-01-01T12:00:00Z"}
        result = self.tally(
            commits=[commit(SHA_A, at="2026-01-01T10:00:00-07:00")],
            reviews=[review("2026-01-01T17:05:00Z")],
            comments=[early_ask],
        )
        rabbit = result.bots["coderabbit"]
        self.assertEqual((rabbit.explicit_rounds, rabbit.automatic_rounds), (0, 1))

    def test_a_refusal_before_an_ask_does_not_time_the_round(self) -> None:
        def review(body: str, at: str) -> dict[str, object]:
            return {
                "author": {"login": RABBIT},
                "commit": {"oid": SHA_A},
                "body": body,
                "submittedAt": at,
            }

        result = self.tally(
            commits=[commit(SHA_A, at="2026-01-01T01:00:00Z")],
            reviews=[
                review(REFUSED, "2026-01-01T02:00:00Z"),
                review("Looks fine.", "2026-01-01T04:00:00Z"),
            ],
            comments=[{**comment(f"@{RABBIT} review"), "createdAt": "2026-01-01T03:00:00Z"}],
        )
        rabbit = result.bots["coderabbit"]
        self.assertEqual((rabbit.explicit_rounds, rabbit.automatic_rounds), (1, 0))

    def test_qodo_rounds_follow_its_standing_comment_and_asks_with_no_classes(self) -> None:
        standing = comment(QODO_COMMENT, association="NONE", login=QODO, kind="Bot")
        both = self.tally(comments=[standing, comment("/review"), comment("/review")])
        self.assertEqual(both.bots["qodo"].rounds, [2])
        alone = self.tally(comments=[standing])
        self.assertEqual(alone.bots["qodo"].rounds, [1])
        none = self.tally(comments=[])
        self.assertEqual(none.bots["qodo"].rounds, [])
        heads_only = self.tally(
            reviews=[{"author": {"login": QODO}, "commit": {"oid": SHA_A}, "body": "x"}] * 3
        )
        self.assertEqual(heads_only.bots["qodo"].rounds, [])
        row = bm.review_bot_rows([both])[2]
        start = bm.REVIEW_BOT_HEADERS.index("Automatic rounds (count)")
        self.assertEqual(row[1], "qodo")
        self.assertEqual(row[start : start + 3], ["n/a", "n/a", "n/a"])

    def test_the_review_query_fetches_what_the_gate_readers_read(self) -> None:
        reviews = bm.REVIEW_QUERY.split("reviews(")[1].split("reviewThreads(")[0]
        comments = bm.REVIEW_QUERY.split("comments(first: 100)")[1].split("timelineItems")[0]
        self.assertIn("body", reviews)
        for field in ("authorAssociation", "isMinimized", "body", "createdAt", "__typename"):
            self.assertIn(field, comments)

    def test_local_findings_sum_and_unknown_is_counted_apart(self) -> None:
        comments = [attest(SHA_A, "2"), attest(SHA_B, "unknown"), attest(SHA_C, "0")]
        heads = [commit(SHA_A), commit(SHA_B), commit(SHA_C)]
        result = self.tally(commits=heads, comments=comments)
        self.assertEqual(result.local_findings, 2)
        self.assertEqual(result.local_unknown, 1)

    def test_an_attestation_is_trusted_only_under_every_condition(self) -> None:
        fenced = f"```\n{marker(SHA_A, '9')}\n```"
        comments = [
            comment(marker(SHA_A, "1"), association="NONE"),
            comment(marker(SHA_A, "2"), minimized=True),
            comment(marker(SHA_A, "3", base="other")),
            comment(fenced),
            comment(f"prose {marker(SHA_A, '4')}"),
            comment(f"text\n{marker(SHA_B, '5')}\nmore"),
        ]
        heads = [commit(SHA_A), commit(SHA_B)]
        self.assertEqual(
            bm.attestations(pr_payload(commits=heads, comments=comments)), {SHA_B: "5"}
        )

    def test_the_first_attestation_of_a_head_wins_as_in_the_gate(self) -> None:
        comments = [attest(SHA_A, "2"), attest(SHA_A, "0"), attest(SHA_B, "unknown")]
        heads = [commit(SHA_A), commit(SHA_B), commit(SHA_C)]
        pr = pr_payload(commits=heads, comments=comments)
        self.assertEqual(bm.attestations(pr), {SHA_A: "2", SHA_B: "unknown"})
        gate = pr_review_rounds.attestation({**pr, "headRefOid": SHA_A})
        self.assertEqual(gate, "2")
        result = self.tally(commits=heads, comments=comments)
        self.assertEqual((result.local_findings, result.local_unknown), (2, 1))

    def test_an_attestation_counts_only_for_a_read_commit(self) -> None:
        pr = pr_payload(commits=[commit(SHA_A)], comments=[attest(SHA_A, "1"), attest(SHA_B, "4")])
        self.assertEqual(bm.attestations(pr), {SHA_A: "1"})

    def test_attestations_use_the_gates_fence_rule_and_no_local_copy(self) -> None:
        tilde = f"~~~\n{marker(SHA_A, '7')}\n~~~"
        heads = [commit(SHA_A), commit(SHA_B)]
        pr = pr_payload(commits=heads, comments=[comment(tilde), attest(SHA_B, "1")])
        self.assertEqual(bm.attestations(pr), {SHA_B: "1"})
        self.assertIsNone(pr_review_rounds.attestation({**pr, "headRefOid": SHA_A}))

    def test_bot_findings_missed_by_clean_local_review_and_on_green_heads(self) -> None:
        threads = [
            thread(RABBIT, SHA_A),
            thread(RABBIT, SHA_B),
            thread(QODO, SHA_A),
            thread("someone", SHA_A),
        ]
        result = self.tally(
            commits=[commit(SHA_A, "SUCCESS"), commit(SHA_B, "FAILURE")],
            comments=[attest(SHA_A, "0"), attest(SHA_B, "3")],
            reviewThreads=threads,
        )
        rabbit = result.bots["coderabbit"]
        self.assertEqual(rabbit.findings, 2)
        self.assertEqual(rabbit.missed_by_local, 1)
        self.assertEqual(rabbit.findings_on_green_heads, 1)
        self.assertEqual(result.bots["qodo"].findings, 1)
        self.assertEqual(result.bots["copilot"].findings, 0)

    def test_failing_heads_and_those_after_a_clean_attestation(self) -> None:
        result = self.tally(
            commits=[commit(SHA_A, "FAILURE"), commit(SHA_B, "ERROR"), commit(SHA_C, "SUCCESS")],
            comments=[attest(SHA_A, "0"), attest(SHA_B, "1")],
        )
        self.assertEqual(result.failing_heads, 2)
        self.assertEqual(result.failing_after_clean_local, 1)

    def test_head_state_reads_the_status_rollup(self) -> None:
        def state(value: str | None) -> str:
            return bm.head_state(commit(SHA_A, value)["commit"])  # type: ignore[arg-type]

        self.assertEqual(state("SUCCESS"), "green")
        self.assertEqual([state("FAILURE"), state("ERROR")], ["failed", "failed"])
        self.assertEqual([state("PENDING"), state("EXPECTED"), state(None)], ["other"] * 3)

    def test_a_cut_connection_is_recorded_as_truncated(self) -> None:
        pr = pr_payload()
        pr["commits"] = {"pageInfo": {"hasNextPage": True}, "nodes": []}
        result = bm.ReviewMetrics(name="alpha")
        bm.review_pr(pr, result, "main")
        self.assertEqual(result.truncated, [f"PR 1 commits past {bm.COMMIT_CAP}"])
        note = bm.review_notes([result])[0]
        self.assertIn(f"PR 1 commits past {bm.COMMIT_CAP}", note)
        self.assertNotIn(str(bm.PR_CAP), note)


class PolicyTests(unittest.TestCase):
    @staticmethod
    def payload(text: str) -> dict[str, str]:
        return {"content": base64.b64encode(text.encode()).decode()}

    def fetch(
        self, *, side_effect: Exception | None = None, return_value: object = None
    ) -> tuple[dict[str, str], bool, str]:
        patch = unittest.mock.patch.object(
            bm, "run_gh", side_effect=side_effect, return_value=return_value
        )
        with patch:
            return bm.fetch_policy("o", "alpha", "develop")

    def test_a_404_reads_the_hub_default_marked_as_such(self) -> None:
        triggers, default, error = self.fetch(side_effect=bm.GhError("gh: Not Found (HTTP 404)"))
        self.assertEqual(error, "")
        hub: dict[str, Any] = json.loads(DEFAULT_POLICY.read_text(encoding="utf-8"))["review"][
            "bots"
        ]
        self.assertTrue(default)
        self.assertEqual(triggers, {bot: hub[bot]["trigger"] for bot in bm.BOT_LOGINS})

    def test_a_422_is_absent_as_the_gate_reads_it(self) -> None:
        _triggers, default, error = self.fetch(
            side_effect=bm.GhError("gh: No commit found (HTTP 422)")
        )
        self.assertEqual(error, "")
        self.assertTrue(default)

    def test_a_read_carrying_no_content_is_an_error(self) -> None:
        payloads: list[object] = [{"content": None}, {"content": ""}, []]
        for payload in payloads:
            triggers, _default, error = self.fetch(return_value=payload)
            self.assertEqual(triggers, {})
            self.assertIn("carried no content", error)

    def test_any_other_error_is_an_error_not_absent(self) -> None:
        triggers, _default, error = self.fetch(side_effect=bm.GhError("gh: Forbidden (HTTP 403)"))
        self.assertEqual(triggers, {})
        self.assertIn("403", error)

    def test_a_file_stating_no_review_section_reads_the_default_marked(self) -> None:
        text = json.dumps({"version": 1, "guard": {}})
        _triggers, default, error = self.fetch(return_value=self.payload(text))
        self.assertEqual(error, "")
        self.assertTrue(default)

    def test_triggers_are_read_per_bot(self) -> None:
        text = policy_text(qodo="explicit", coderabbit="off")
        triggers, _default, error = self.fetch(return_value=self.payload(text))
        self.assertEqual(error, "")
        self.assertEqual(triggers, {"copilot": "auto", "coderabbit": "off", "qodo": "explicit"})

    def test_a_policy_the_gate_refuses_is_an_error(self) -> None:
        data: dict[str, Any] = json.loads(policy_text(copilot="explicit"))
        data["review"]["bots"]["copilot"]["gate"] = False
        triggers, _default, error = self.fetch(return_value=self.payload(json.dumps(data)))
        self.assertEqual(triggers, {})
        self.assertIn("gate false", error)

    def test_a_policy_omitting_a_bot_is_an_error(self) -> None:
        data: dict[str, Any] = json.loads(policy_text())
        del data["review"]["bots"]["qodo"]
        triggers, _default, error = self.fetch(return_value=self.payload(json.dumps(data)))
        self.assertEqual(triggers, {})
        self.assertIn("missing qodo", error)

    def test_invalid_json_is_an_error(self) -> None:
        _triggers, _default, error = self.fetch(return_value=self.payload("{nope"))
        self.assertIn("unreadable", error)


def page(
    numbers: list[int], more: bool, total: int, branch: str | None = "main"
) -> dict[str, object]:
    nodes = [pr_payload() | {"number": n} for n in numbers]
    return {
        "repository": {"defaultBranchRef": {"name": branch} if branch else None},
        "search": {
            "issueCount": total,
            "pageInfo": {"hasNextPage": more, "endCursor": "c" if more else None},
            "nodes": nodes,
        },
    }


def quiet_rest(args: list[str]) -> object:
    if "contents" in args[1] or "branches" in args[1]:
        raise bm.GhError("gh: Not Found (HTTP 404)")
    if "actions/workflows" in args[1]:
        return [{"workflows": []}]
    return []


class ReviewCollectTests(unittest.TestCase):
    def collect(self, pages: list[dict[str, object]]) -> bm.ReviewMetrics:
        with (
            unittest.mock.patch.object(bm, "graphql", side_effect=pages) as gql,
            unittest.mock.patch.object(bm, "run_gh", side_effect=quiet_rest),
        ):
            result = bm.collect_reviews("o", "alpha", datetime.date(2026, 1, 1))
        self.gql = gql
        return result

    def test_the_search_is_ordered_and_scoped_to_the_window(self) -> None:
        self.collect([page([], False, 0)])
        variables: dict[str, Any] = self.gql.call_args_list[0].args[1]
        self.assertIn("merged:>=2026-01-01", variables["search"])
        self.assertIn("sort:created-desc", variables["search"])
        self.assertNotIn("after", variables)

    def test_pages_are_followed_with_the_cursor(self) -> None:
        result = self.collect([page([1, 2], True, 3), page([3], False, 3)])
        self.assertEqual(result.prs, 3)
        self.assertEqual(self.gql.call_args_list[1].args[1]["after"], "c")
        self.assertEqual(result.truncated, [])

    def test_the_hard_cap_stops_reading_and_is_reported(self) -> None:
        with unittest.mock.patch.object(bm, "PR_CAP", 3):
            result = self.collect([page([1, 2], True, 9), page([3, 4], True, 9)])
        self.assertEqual(result.prs, 3)
        self.assertEqual(self.gql.call_count, 2)
        self.assertEqual(result.truncated, ["9 merged PRs, 3 read"])

    def test_exactly_the_cap_is_not_truncated(self) -> None:
        with unittest.mock.patch.object(bm, "PR_CAP", 2):
            result = self.collect([page([1, 2], False, 2)])
        self.assertEqual(result.truncated, [])

    def test_a_null_node_is_a_reported_error(self) -> None:
        bad = {"data": {"search": {"nodes": [None]}}}
        started: list[list[str]] = []

        def fake_run(argv: list[str]) -> tuple[int, str, str]:
            started.append(argv)
            return 0, json.dumps(bad), ""

        def routed(query: str, variables: dict[str, object], **_: object) -> gh_graphql.Response:
            return gh_graphql.request(query, variables, run=fake_run)

        with (
            unittest.mock.patch.object(bm, "request", routed),
            self.assertRaises(bm.GhError),
        ):
            bm.collect_reviews("o", "alpha", datetime.date(2026, 1, 1))
        self.assertEqual(len(started), 1)

    def test_a_graphql_error_becomes_a_gh_error(self) -> None:
        with (
            unittest.mock.patch.object(
                bm, "request", side_effect=gh_graphql.GraphQLError("boom", "detail")
            ),
            self.assertRaises(bm.GhError) as raised,
        ):
            bm.collect_reviews("o", "alpha", datetime.date(2026, 1, 1))
        self.assertIn("detail", str(raised.exception))

    def test_a_walk_error_becomes_a_gh_error_and_main_names_it(self) -> None:
        stuck = page([1], True, 2)
        stuck["search"]["pageInfo"]["endCursor"] = None  # type: ignore[index]
        with (
            unittest.mock.patch.object(bm, "graphql", return_value=stuck),
            self.assertRaises(bm.GhError) as raised,
        ):
            bm.collect_reviews("o", "alpha", datetime.date(2026, 1, 1))
        self.assertIn("without a cursor", str(raised.exception))
        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", return_value=stuck),
            unittest.mock.patch.object(
                bm,
                "run_gh",
                side_effect=lambda args: {"usageItems": []} if args[0] == "api" else [],
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha"])
        self.assertEqual(code, 1)
        self.assertIn("backlog_metrics.py: reading the review figures failed", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_a_repeated_pr_is_counted_once_and_noted(self) -> None:
        result = self.collect([page([1, 2], True, 3), page([2, 3], False, 3)])
        self.assertEqual(result.prs, 3)
        self.assertEqual(result.duplicates_skipped, 1)
        self.assertIn("counted once", bm.review_notes([result])[0])

    def test_the_policy_is_read_at_develop_where_it_exists(self) -> None:
        seen: list[str] = []

        def fake(args: list[str]) -> object:
            seen.append(args[1])
            if "contents" in args[1]:
                raise bm.GhError("gh: Not Found (HTTP 404)")
            return []

        with (
            unittest.mock.patch.object(bm, "graphql", return_value=page([], False, 0)),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
        ):
            result = bm.collect_reviews("o", "alpha", datetime.date(2026, 1, 1))
        self.assertEqual(result.policy_branch, "develop")
        self.assertTrue(any("contents" in u and "ref=develop" in u for u in seen))
        self.assertTrue(any("commits" in u and "sha=develop" in u for u in seen))

    def test_without_develop_the_default_branch_is_read(self) -> None:
        for status in ("404", "422"):
            absent = bm.GhError(f"gh: Not Found (HTTP {status})")
            with unittest.mock.patch.object(bm, "run_gh", side_effect=absent):
                self.assertEqual(bm.policy_branch("o", "a", "main"), ("main", ""))
        with unittest.mock.patch.object(bm, "run_gh", side_effect=bm.GhError("gh: x (HTTP 500)")):
            branch, error = bm.policy_branch("o", "a", "main")
        self.assertEqual(branch, "")
        self.assertIn("500", error)

    def test_a_failed_develop_probe_prints_no_branch_and_exits_one(self) -> None:
        def fake(args: list[str]) -> object:
            if "branches" in args[1]:
                raise bm.GhError("gh: Server Error (HTTP 500)")
            return {}

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", return_value=page([], False, 0)),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha"])
        self.assertEqual(code, 1)
        self.assertIn("| copilot | error | n/a |", out.getvalue())
        self.assertEqual(
            err.getvalue(), "backlog_metrics.py: alpha: reading the develop branch failed\n"
        )
        self.assertIn("alpha: reading the develop branch failed: gh: Server Error", out.getvalue())

    def test_a_failed_history_keeps_the_trigger_and_exits_one(self) -> None:
        text = policy_text(qodo="explicit")
        body = {"content": base64.b64encode(text.encode()).decode()}

        def fake(args: list[str]) -> object:
            if "contents" in args[1]:
                return body
            if "commits" in args[1]:
                raise bm.GhError("gh: Server Error (HTTP 500)")
            return {}

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", return_value=page([], False, 0)),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha"])
        self.assertEqual(code, 1)
        self.assertIn("| qodo | explicit | develop |", out.getvalue())
        self.assertIn("history failed", out.getvalue())
        self.assertEqual(
            err.getvalue(), "backlog_metrics.py: alpha: reading the policy history failed\n"
        )

    def test_history_reports_more_only_past_the_cap(self) -> None:
        def commits(count: int) -> list[dict[str, object]]:
            return [{"commit": {"committer": {"date": "2026-01-03T00:00:00Z"}}}] * count

        since = datetime.date(2026, 1, 1)
        with unittest.mock.patch.object(bm, "run_gh", return_value=commits(bm.HISTORY_CAP)) as run:
            dates, _ = bm.fetch_policy_changes("o", "a", "main", since)
        self.assertEqual(len(dates), bm.HISTORY_CAP)
        self.assertIn(f"per_page={bm.HISTORY_CAP + 1}", run.call_args.args[0][1])
        with unittest.mock.patch.object(bm, "run_gh", return_value=commits(bm.HISTORY_CAP + 1)):
            dates, _ = bm.fetch_policy_changes("o", "a", "main", since)
        self.assertEqual(dates[-1], f"more than {bm.HISTORY_CAP} commits")
        self.assertEqual(len(dates), bm.HISTORY_CAP + 1)

    def test_a_missing_default_branch_is_an_error_not_an_empty_history(self) -> None:
        result = self.collect([page([], False, 0, branch=None)])
        self.assertEqual(result.policy_read, "default branch")
        self.assertIn("reading the default branch failed", bm.review_notes([result])[0])

    def test_the_history_read_names_the_branch_path_and_window(self) -> None:
        with unittest.mock.patch.object(bm, "run_gh", return_value=[]) as run:
            bm.fetch_policy_changes("o", "alpha", "main", datetime.date(2026, 1, 1))
        url: str = run.call_args.args[0][1]
        for part in (
            "path=.github%2Fagent-policy.json",
            "sha=main",
            "since=2026-01-01T",
            "per_page=11",
        ):
            self.assertIn(part, url)

    def test_history_dates_and_notes(self) -> None:
        commits = [{"commit": {"committer": {"date": "2026-01-03T10:00:00Z"}}}]
        with unittest.mock.patch.object(bm, "run_gh", return_value=commits):
            dates, error = bm.fetch_policy_changes("o", "alpha", "main", datetime.date(2026, 1, 1))
        self.assertEqual((dates, error), (["2026-01-03"], ""))
        result = bm.ReviewMetrics(name="alpha", policy_changes=dates)
        self.assertIn("2026-01-03", bm.review_notes([result])[0])

    def test_any_history_error_including_a_404_is_an_error(self) -> None:
        since = datetime.date(2026, 1, 1)
        for status in ("404", "500"):
            with unittest.mock.patch.object(
                bm, "run_gh", side_effect=bm.GhError(f"gh: x (HTTP {status})")
            ):
                dates, error = bm.fetch_policy_changes("o", "a", "main", since)
            self.assertEqual(dates, [])
            self.assertIn(status, error)

    def test_a_policy_error_still_writes_the_report_and_exits_one(self) -> None:
        def fake(args: list[str]) -> object:
            if args[0] == "api" and "contents" in args[1]:
                raise bm.GhError("gh: Forbidden (HTTP 403)")
            if args[0] == "api" and "commits" in args[1]:
                return []
            if args[0] == "api":
                return {"usageItems": []}
            return []

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", return_value=page([], False, 0)),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha"])
        self.assertEqual(code, 1)
        self.assertIn("Review return on cost, per bot", out.getvalue())
        self.assertIn("| error |", out.getvalue())
        self.assertEqual(
            err.getvalue(), "backlog_metrics.py: alpha: reading the policy file failed\n"
        )

    def test_a_failed_review_query_still_writes_the_backlog_report_and_exits_one(self) -> None:
        def fake(args: list[str]) -> object:
            if args[0] == "api":
                return {"usageItems": []}
            return [issue("bug")] if args[0] == "issue" else [{"number": 1}]

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", side_effect=bm.GhError("null node")),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha", "--billing"])
        self.assertEqual(code, 1)
        report = out.getvalue()
        self.assertIn("| [alpha](https://github.com/o/alpha) |", report)
        self.assertIn("Actions minutes", report)
        self.assertIn("Review figures were unavailable: null node", report)
        self.assertNotIn("Review return on cost", report)
        self.assertEqual(
            err.getvalue(), "backlog_metrics.py: reading the review figures failed: null node\n"
        )

    def test_both_formats_carry_the_review_tables(self) -> None:
        result = bm.ReviewMetrics(name="alpha", bots={"copilot": bm.BotStats(rounds=[1, 3])})
        start, end = datetime.date(2026, 1, 1), datetime.date(2026, 1, 8)
        md = bm.render_markdown(start, end, [metrics()], [], [result])
        figures = bm.billing_data("2026-01", [], None, "x")
        doc: dict[str, Any] = json.loads(
            bm.render_json(start, end, [metrics()], [], [result], figures)
        )
        self.assertIn("| alpha | copilot | n/a | n/a | 0 | 0 | n/a | n/a | n/a | 2.0 | 3 |", md)
        self.assertIn("Threaded findings (count)", md)
        bots = doc["repositories"][0]["review"]["bots"]
        self.assertEqual(bots["copilot"]["rounds_per_reviewed_pr_mean"], 2.0)
        self.assertEqual(bots["copilot"]["rounds_per_reviewed_pr_max"], 3)

    def test_a_side_reviewer_row_prints_each_round_class(self) -> None:
        stats = bm.BotStats(automatic_rounds=4, explicit_rounds=2, unclassified_rounds=1)
        result = bm.ReviewMetrics(name="alpha", bots={"coderabbit": stats})
        row = bm.review_bot_rows([result])[0]
        start = bm.REVIEW_BOT_HEADERS.index("Automatic rounds (count)")
        self.assertEqual(
            bm.REVIEW_BOT_HEADERS[start : start + 3],
            ("Automatic rounds (count)", "Explicit rounds (count)", "Unclassified rounds (count)"),
        )
        self.assertEqual(row[start : start + 3], ["4", "2", "1"])
        self.assertEqual(len(row), len(bm.REVIEW_BOT_HEADERS))


def attention_page(
    prs: list[dict[str, object]], more: bool = False, develop: bool = True
) -> dict[str, object]:
    return {
        "repository": {
            "defaultBranchRef": {"name": "main"},
            "develop": {"name": "develop"} if develop else None,
            "pullRequests": {
                "pageInfo": {"hasNextPage": more, "endCursor": "c" if more else None},
                "nodes": prs,
            },
        }
    }


def open_pr(number: int, *contexts: dict[str, object], **fields: object) -> dict[str, object]:
    rollup = {"contexts": {"pageInfo": {"hasNextPage": False}, "nodes": list(contexts)}}
    return {
        "number": number,
        "title": f"PR {number}",
        "url": f"u{number}",
        "isDraft": False,
        "updatedAt": "2026-11-23T00:00:00Z",
        "baseRefName": "develop",
        "author": {"login": "dependabot"},
        "headRefOid": "h",
        "commits": {"nodes": [{"commit": {"oid": "h", "statusCheckRollup": rollup}}]},
    } | fields


def check(
    name: str, conclusion: str, suite: int | None = None, status: str = "COMPLETED"
) -> dict[str, object]:
    node: dict[str, object] = {
        "__typename": "CheckRun",
        "name": name,
        "status": status,
        "conclusion": conclusion,
    }
    if suite is not None:
        node["checkSuite"] = {
            "databaseId": suite,
            "status": status,
            "workflowRun": {"databaseId": suite, "workflow": {"databaseId": 1}},
        }
    return node


def run_record(
    workflow: str, conclusion: str, day: str, url: str, event: str = "push"
) -> dict[str, object]:
    return {
        "event": event,
        "attempt": 1,
        "workflowDatabaseId": sum(map(ord, workflow)),
        "workflowName": workflow,
        "conclusion": conclusion,
        "createdAt": f"{day}T00:00:00Z",
        "url": url,
    }


class AttentionTests(unittest.TestCase):
    START = datetime.date(2026, 11, 17)
    NOW = datetime.datetime(2026, 11, 24, 8, 0, tzinfo=datetime.UTC)

    def attention(
        self,
        prs: list[dict[str, object]],
        runs: dict[str, list[dict[str, object]]] | None = None,
        states: dict[int, str] | None = None,
        branch_days: int = 30,
        **kwargs: object,
    ) -> dict[str, object]:
        """Collect with `runs` per branch, every workflow active unless `states` says otherwise."""
        runs = runs or {}
        known = {int(str(r["workflowDatabaseId"])) for rs in runs.values() for r in rs}
        listed = [{"id": i, "state": (states or {}).get(i, "active")} for i in sorted(known)]

        def fake(args: list[str]) -> object:
            if args[0] == "api":
                return [{"workflows": listed}]
            return runs.get(args[args.index("--branch") + 1], [])

        with (
            unittest.mock.patch.object(
                bm,
                "graphql",
                side_effect=[attention_page(prs, **kwargs)],  # type: ignore[arg-type]
            ),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
        ):
            return bm.collect_attention("o", "alpha", self.START, self.NOW, 7, branch_days)

    def test_a_failing_check_or_status_names_the_pull_request(self) -> None:
        failing = open_pr(
            1,
            check("compile", "FAILURE"),
            check("lint", "SUCCESS"),
            {
                "__typename": "StatusContext",
                "context": "ci/legacy",
                "state": "ERROR",
                "createdAt": "2026-11-23T00:00:00Z",
            },
        )
        result = self.attention([failing])
        self.assertEqual(
            result["failing_pull_requests"],
            [
                {
                    "number": 1,
                    "title": "PR 1",
                    "html_url": "u1",
                    "author": "dependabot",
                    "base_branch": "develop",
                    "failing_checks": ["compile", "ci/legacy"],
                }
            ],
        )

    def test_each_failing_conclusion_counts_and_cancelled_does_not(self) -> None:
        for conclusion in sorted(bm.FAILING_CHECKS):
            with self.subTest(conclusion=conclusion):
                result = self.attention([open_pr(1, check("x", conclusion))])
                self.assertEqual(len(result["failing_pull_requests"]), 1)  # type: ignore[arg-type]
        result = self.attention([open_pr(1, check("x", "CANCELLED"))])
        self.assertEqual(result["failing_pull_requests"], [])

    def test_a_draft_is_in_no_list(self) -> None:
        draft = open_pr(1, check("x", "FAILURE"), isDraft=True, updatedAt="2026-01-01T00:00:00Z")
        result = self.attention([draft])
        self.assertEqual((result["failing_pull_requests"], result["stale_pull_requests"]), ([], []))

    def test_a_stale_pull_request_has_no_failing_check_and_a_failing_one_is_not_stale(self) -> None:
        old = "2026-11-17T08:00:00Z"
        stale = open_pr(1, check("x", "SUCCESS"), updatedAt=old)
        failing = open_pr(2, check("x", "FAILURE"), updatedAt=old)
        fresh = open_pr(3, updatedAt="2026-11-17T08:00:01Z")
        result = self.attention([stale, failing, fresh])
        self.assertEqual([p["number"] for p in result["stale_pull_requests"]], [1])  # type: ignore[attr-defined]
        self.assertEqual(result["stale_pull_requests"][0]["updated_at"], old)  # type: ignore[index]
        self.assertEqual([p["number"] for p in result["failing_pull_requests"]], [2])  # type: ignore[attr-defined]

    def test_a_rerun_workflow_counts_by_its_newest_run(self) -> None:
        rerun = open_pr(
            1, check("compile", "FAILURE", suite=10), check("compile", "SUCCESS", suite=11)
        )
        self.assertEqual(self.attention([rerun])["failing_pull_requests"], [])
        failed_again = open_pr(
            2, check("compile", "SUCCESS", suite=10), check("compile", "FAILURE", suite=11)
        )
        self.assertEqual(len(self.attention([failed_again])["failing_pull_requests"]), 1)  # type: ignore[arg-type]

    def test_a_failure_of_a_workflow_with_a_newer_unfinished_run_is_superseded(self) -> None:
        superseded = open_pr(
            1,
            check("lint", "FAILURE", suite=10),
            check("compile", "", suite=11, status="IN_PROGRESS"),
        )
        self.assertEqual(self.attention([superseded])["failing_pull_requests"], [])

    def test_two_workflows_sharing_a_name_are_told_apart_by_id(self) -> None:
        failing = {**run_record("CI", "failure", "2026-11-22", "a"), "workflowDatabaseId": 1}
        passing = {**run_record("CI", "success", "2026-11-23", "b"), "workflowDatabaseId": 2}
        result = self.attention([], {"main": [passing, failing]})
        self.assertEqual([e["html_url"] for e in result["failing_branches"]], ["a"])  # type: ignore[attr-defined]
        self.assertEqual(result["recovered_branches"], [])

    def test_the_query_reads_the_head_check_suites_the_gate_reads(self) -> None:
        self.assertIn("checkSuites(last: 50)", bm.ATTENTION_QUERY)
        self.assertIn(f"contexts(first: {pr_review_checks.CHECKS_WINDOW})", bm.ATTENTION_QUERY)

    def test_the_lean_query_reads_no_check_detail_and_walks_the_same_connection(self) -> None:
        for field in sorted(bm.CHECK_DETAIL_FIELDS):
            self.assertNotIn(field, bm.ATTENTION_LEAN_QUERY)
        self.assertIn("statusCheckRollup { state }", bm.ATTENTION_LEAN_QUERY)
        head = bm.ATTENTION_TEMPLATE.split("@CHECKS@")[0]
        self.assertTrue(bm.ATTENTION_QUERY.startswith(head))
        self.assertTrue(bm.ATTENTION_LEAN_QUERY.startswith(head))

    def test_a_copilot_review_run_is_not_a_branch_failure(self) -> None:
        runs = {
            "develop": [run_record(bm.REVIEW_WORKFLOW, "failure", "2026-11-23", "c", "dynamic")]
        }
        self.assertEqual(self.attention([], runs)["failing_branches"], [])

    def test_a_review_run_named_by_its_run_name_is_not_a_branch_failure(self) -> None:
        review = {**run_record("dynamic/copilot", "failure", "2026-11-23", "c", "dynamic")}
        review["name"] = bm.REVIEW_WORKFLOW
        self.assertEqual(self.attention([], {"develop": [review]})["failing_branches"], [])

    def test_a_cancelled_run_after_a_failure_is_neither_recovery_nor_latest(self) -> None:
        runs = {
            "main": [
                run_record("Build", "cancelled", "2026-11-23", "b2"),
                run_record("Build", "failure", "2026-11-22", "b1"),
                run_record("Fork", "failure", "2026-11-23", "f1", event="pull_request"),
            ]
        }
        result = self.attention([], runs)
        self.assertEqual([e["html_url"] for e in result["failing_branches"]], ["b1"])  # type: ignore[attr-defined]
        self.assertEqual(result["recovered_branches"], [])

    def test_the_caps_are_named_where_reached(self) -> None:
        prs = [open_pr(n) for n in range(1, bm.PR_CAP + 2)]
        runs = {
            "main": [run_record("Build", "success", "2026-11-23", "r")] * bm.ATTENTION_RUN_LIMIT
        }
        result = self.attention(prs, runs, more=True)
        self.assertEqual(
            result["truncated"],
            [
                f"open pull requests cut at {bm.PR_CAP}",
                f"runs of main cut at {bm.ATTENTION_RUN_LIMIT}",
            ],
        )

    def test_stale_days_reaches_the_read(self) -> None:
        seen: list[int] = []

        def read(
            owner: str, name: str, since: object, now: object, stale_days: int, branch_days: int
        ) -> dict[str, Any]:
            seen.append(stale_days)
            return {}

        with (
            unittest.mock.patch.object(bm, "collect_attention", side_effect=read),
            unittest.mock.patch.object(bm, "graphql", return_value=page([], False, 0)),
            unittest.mock.patch.object(bm, "run_gh", side_effect=quiet_rest),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            bm.main(["--owner", "o", "--repo", "alpha", "--format", "json", "--stale-days", "3"])
        self.assertEqual(seen, [3])

    def test_a_cut_check_list_is_named(self) -> None:
        pr = open_pr(5, check("x", "SUCCESS"))
        pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["pageInfo"] = {  # type: ignore[index]
            "hasNextPage": True
        }
        self.assertEqual(
            self.attention([pr])["truncated"],
            [f"checks of #5 cut at {pr_review_checks.CHECKS_WINDOW}"],
        )

    def test_a_failing_latest_run_names_the_workflow_and_a_recovered_one_is_apart(self) -> None:
        runs = {
            "main": [
                run_record("Build", "failure", "2026-11-23", "b2"),
                run_record("Build", "failure", "2026-11-22", "b1"),
                run_record("Build", "success", "2026-11-21", "b0"),
                run_record("CodeQL", "success", "2026-11-23", "c2"),
                run_record("CodeQL", "failure", "2026-11-20", "c1"),
                run_record("Old", "failure", "2026-10-30", "o1"),
                run_record("Cancelled", "cancelled", "2026-11-23", "x1"),
                run_record("Running", "", "2026-11-23", "r1"),
            ],
            "develop": [run_record("Build", "timed_out", "2026-11-23", "d1")],
        }
        result = self.attention([], runs)
        self.assertEqual(
            result["failing_branches"],
            [
                {
                    "branch": "main",
                    "workflow": "Build",
                    "conclusion": "failure",
                    "html_url": "b2",
                    "created_at": "2026-11-23T00:00:00Z",
                    "failed_runs_in_window": 2,
                },
                {
                    "branch": "main",
                    "workflow": "Old",
                    "conclusion": "failure",
                    "html_url": "o1",
                    "created_at": "2026-10-30T00:00:00Z",
                    "failed_runs_in_window": 0,
                },
                {
                    "branch": "develop",
                    "workflow": "Build",
                    "conclusion": "timed_out",
                    "html_url": "d1",
                    "created_at": "2026-11-23T00:00:00Z",
                    "failed_runs_in_window": 1,
                },
            ],
        )
        self.assertEqual(
            result["recovered_branches"],
            [
                {
                    "branch": "main",
                    "workflow": "CodeQL",
                    "html_url": "c1",
                    "created_at": "2026-11-23T00:00:00Z",
                    "failed_runs_in_window": 1,
                }
            ],
        )

    def test_a_disabled_or_deleted_workflow_is_in_neither_list(self) -> None:
        build = {**run_record("Build", "failure", "2026-11-23", "b"), "workflowDatabaseId": 1}
        gone = {**run_record("Gone", "failure", "2026-11-23", "g"), "workflowDatabaseId": 2}
        off = {**run_record("Off", "failure", "2026-11-23", "o"), "workflowDatabaseId": 3}
        healed = {**run_record("Healed", "success", "2026-11-23", "h2"), "workflowDatabaseId": 4}
        was = {**run_record("Healed", "failure", "2026-11-22", "h1"), "workflowDatabaseId": 4}
        runs = {"develop": [build, gone, off, healed, was]}
        states = {2: "deleted", 3: "disabled_manually", 4: "disabled_inactivity"}
        result = self.attention([], runs, states)
        self.assertEqual([e["workflow"] for e in result["failing_branches"]], ["Build"])  # type: ignore[attr-defined]
        self.assertEqual(result["recovered_branches"], [])

    def test_a_workflow_absent_from_the_list_decides_nothing(self) -> None:
        run = {**run_record("Build", "failure", "2026-11-23", "b"), "workflowDatabaseId": 1}
        with (
            unittest.mock.patch.object(
                bm, "graphql", side_effect=[attention_page([], develop=False)]
            ),
            unittest.mock.patch.object(
                bm, "run_gh", side_effect=lambda a: [{"workflows": []}] if a[0] == "api" else [run]
            ),
        ):
            result = bm.collect_attention("o", "alpha", self.START, self.NOW, 7)
        self.assertEqual(result["failing_branches"], [])

    def test_the_workflow_list_is_read_whole_across_pages(self) -> None:
        pages = [
            {"workflows": [{"id": 1, "state": "active"}, {"id": 2, "state": "deleted"}]},
            {"workflows": [{"id": 3, "state": "active"}]},
        ]
        with unittest.mock.patch.object(bm, "run_gh", return_value=pages) as run:
            active = bm.active_workflows("o", "alpha")
        self.assertEqual(active, {"1", "3"})
        self.assertIn("--paginate", run.call_args.args[0])
        self.assertIn("--slurp", run.call_args.args[0])

    def test_a_run_with_no_readable_date_is_kept(self) -> None:
        runs = {"main": [{**run_record("Build", "failure", "2026-11-23", "b"), "createdAt": ""}]}
        result = self.attention([], runs)
        self.assertEqual([e["html_url"] for e in result["failing_branches"]], ["b"])  # type: ignore[attr-defined]
        self.assertEqual(result["failing_branches"][0]["created_at"], "")  # type: ignore[index]

    def test_a_deciding_run_older_than_the_bound_decides_nothing(self) -> None:
        stale = run_record("Stale", "failure", "2026-10-25", "s")
        edge = {**run_record("Edge", "failure", "2026-10-25", "e"), "workflowDatabaseId": 9}
        edge["createdAt"] = "2026-10-25T08:00:00Z"
        runs = {"main": [stale, edge]}
        result = self.attention([], runs)
        self.assertEqual([e["workflow"] for e in result["failing_branches"]], ["Edge"])  # type: ignore[attr-defined]
        self.assertEqual(result["failing_branches"][0]["created_at"], "2026-10-25T08:00:00Z")  # type: ignore[index]

    def test_branch_days_moves_the_bound_for_failing_and_recovered_alike(self) -> None:
        failing = run_record("Build", "failure", "2026-11-10", "f")
        mended = [
            {**run_record("Mended", "success", "2026-11-20", "m2"), "workflowDatabaseId": 8},
            {**run_record("Mended", "failure", "2026-11-18", "m1"), "workflowDatabaseId": 8},
        ]
        runs = {"main": [failing, *mended]}
        wide = self.attention([], runs, branch_days=30)
        self.assertEqual([e["html_url"] for e in wide["failing_branches"]], ["f"])  # type: ignore[attr-defined]
        self.assertEqual([e["html_url"] for e in wide["recovered_branches"]], ["m1"])  # type: ignore[attr-defined]
        self.assertEqual(wide["recovered_branches"][0]["created_at"], "2026-11-20T00:00:00Z")  # type: ignore[index]
        narrow = self.attention([], runs, branch_days=3)
        self.assertEqual(narrow["failing_branches"], [])
        self.assertEqual(narrow["recovered_branches"], [])

    def test_branch_days_reaches_the_read(self) -> None:
        seen: list[int] = []

        def read(*args: object) -> dict[str, Any]:
            seen.append(args[5])  # type: ignore[arg-type]
            return {}

        for argv, want in (([], 30), (["--branch-days", "3"], 3)):
            with (
                unittest.mock.patch.object(bm, "collect_attention", side_effect=read),
                unittest.mock.patch.object(bm, "graphql", return_value=page([], False, 0)),
                unittest.mock.patch.object(bm, "run_gh", side_effect=quiet_rest),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                bm.main(["--owner", "o", "--repo", "alpha", "--format", "json", *argv])
            self.assertEqual(seen.pop(), want)

    def test_only_the_default_branch_is_read_where_develop_is_absent(self) -> None:
        with (
            unittest.mock.patch.object(
                bm, "graphql", side_effect=[attention_page([], develop=False)]
            ),
            unittest.mock.patch.object(
                bm, "run_gh", side_effect=lambda a: [{"workflows": []}] if a[0] == "api" else []
            ) as run,
        ):
            bm.collect_attention("o", "alpha", self.START, self.NOW, 7)
        self.assertEqual(
            [
                c.args[0][c.args[0].index("--branch") + 1]
                for c in run.call_args_list
                if "--branch" in c.args[0]
            ],
            ["main"],
        )

    def test_pull_request_pages_are_followed(self) -> None:
        pages = [attention_page([open_pr(1, check("x", "FAILURE"))], more=True)]
        pages.append(attention_page([open_pr(2, check("x", "FAILURE"))]))
        with (
            unittest.mock.patch.object(bm, "graphql", side_effect=pages),
            unittest.mock.patch.object(
                bm, "run_gh", side_effect=lambda a: [{"workflows": []}] if a[0] == "api" else []
            ),
        ):
            result = bm.collect_attention("o", "alpha", self.START, self.NOW, 7)
        self.assertEqual([p["number"] for p in result["failing_pull_requests"]], [1, 2])

    def test_a_failed_read_leaves_attention_null_and_exits_one(self) -> None:
        def graphql(
            query: str, variables: dict[str, object], tolerate: object = None
        ) -> dict[str, object]:
            if "pullRequests" in query:
                raise bm.GhError("attention down")
            return page([], False, 0)

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", side_effect=graphql),
            unittest.mock.patch.object(bm, "run_gh", side_effect=quiet_rest),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha", "--format", "json"])
        self.assertEqual(code, 1)
        doc: dict[str, Any] = json.loads(out.getvalue())
        self.assertIsNone(doc["repositories"][0]["attention"])
        self.assertIn("Attention lists were unavailable: attention down", doc["notes"])
        self.assertIn("reading the attention lists failed", err.getvalue())

    def test_markdown_reads_no_attention_lists(self) -> None:
        def graphql(
            query: str, variables: dict[str, object], tolerate: object = None
        ) -> dict[str, object]:
            self.assertNotIn("pullRequests", query)
            return page([], False, 0)

        with (
            unittest.mock.patch.object(bm, "graphql", side_effect=graphql),
            unittest.mock.patch.object(bm, "run_gh", side_effect=quiet_rest),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(bm.main(["--owner", "o", "--repo", "alpha"]), 0)


def forbidden(*path: object) -> dict[str, object]:
    """One per-field error of the shape a fine-grained token gets on a head's check detail."""
    return {
        "type": "FORBIDDEN",
        "path": ["repository", "pullRequests", "nodes", 0, "commits", "nodes", 0, "commit", *path],
        "message": "Resource not accessible by personal access token",
    }


def lean_pr(number: int, state: str | None, **fields: object) -> dict[str, object]:
    """An open pull request as the lean query returns it: its head's rollup state alone."""
    rollup = {"state": state} if state else None
    pr = open_pr(number, headRefOid=f"h{number}", **fields)
    pr["commits"] = {"nodes": [{"commit": {"oid": f"h{number}", "statusCheckRollup": rollup}}]}
    return pr


class TokenLimitTests(unittest.TestCase):
    """A token that cannot read check detail, as a fine-grained one cannot on a private repository.

    These drive `gh_graphql.request` itself under a fake `gh`, rather than patching `bm.graphql`,
    because `request` is where a response's `errors` decide whether the read raises.
    """

    START = AttentionTests.START
    NOW = AttentionTests.NOW
    FULL_ERRORS: typing.ClassVar[list[dict[str, object]]] = [
        forbidden("checkSuites", "nodes", 0),
        forbidden("statusCheckRollup", "contexts", "nodes", 0),
    ]

    def forbidden_full_page(self, more: bool = False) -> dict[str, object]:
        """The full query's answer: the errors, and the forbidden nodes read back null."""
        pr = open_pr(1)
        commit: dict[str, Any] = pr["commits"]["nodes"][0]["commit"]  # type: ignore[index]
        commit["statusCheckRollup"]["contexts"]["nodes"] = [None]
        commit["checkSuites"] = {"nodes": [None]}
        return {"data": attention_page([pr], more=more), "errors": self.FULL_ERRORS}

    def read(
        self,
        answers: list[typing.Any],
        runs: dict[str, list[dict[str, object]]] | None = None,
        jobs: dict[int, typing.Any] | None = None,
    ) -> tuple[dict[str, object], list[list[str]], list[list[str]]]:
        """Collect one repository, each `gh api graphql` answered from `answers` in turn.

        An answer carrying errors exits 1 with its JSON still on stdout, as `gh api graphql` does.
        """
        sent: list[list[str]] = []
        rest: list[list[str]] = []
        pending = list(answers)

        def fake_gh(argv: list[str]) -> tuple[int, str, str]:
            sent.append(argv)
            payload = pending.pop(0)
            return (1 if payload.get("errors") else 0), json.dumps(payload), ""

        def fake_rest(args: list[str]) -> object:
            rest.append(args)
            if "--commit" in args:
                return (runs or {}).get(args[args.index("--commit") + 1], [])
            if args[0] == "api" and "actions/workflows" in args[1]:
                return [{"workflows": []}]
            if args[0] == "api":
                run = int(args[1].split("/")[5])
                return [{"jobs": (jobs or {}).get(run, [])}]
            return []

        with (
            unittest.mock.patch.object(
                bm, "request", functools.partial(gh_graphql.request, run=fake_gh)
            ),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake_rest),
        ):
            result = bm.collect_attention("o", "alpha", self.START, self.NOW, 7)
        self.assertEqual(pending, [], "every answer was read")
        return result, sent, rest

    @staticmethod
    def lean_sent(argv: list[str]) -> bool:
        return "checkSuites" not in next(a for a in argv if a.startswith("query="))

    def test_forbidden_check_detail_reads_the_page_again_lean_and_names_what_was_unread(
        self,
    ) -> None:
        failing = lean_pr(1, "FAILURE")
        passing = lean_pr(2, "SUCCESS")
        answers = [self.forbidden_full_page(), {"data": attention_page([failing, passing])}]
        runs = {
            "h1": [
                {
                    **run_record("CI", "failure", "2026-11-23", "r1", "pull_request"),
                    "databaseId": 7,
                    "attempt": 2,
                },
                {
                    **run_record("Lint", "success", "2026-11-23", "r2", "pull_request"),
                    "databaseId": 8,
                },
                {**run_record("Boot", "startup_failure", "2026-11-23", "r3"), "databaseId": 9},
            ]
        }
        jobs = {
            7: [
                {"name": "build", "conclusion": "failure"},
                {"name": "test", "conclusion": "success"},
            ]
        }
        result, sent, rest = self.read(answers, runs, jobs)
        self.assertEqual([self.lean_sent(a) for a in sent], [False, True])
        self.assertEqual(
            [(p["number"], p["failing_checks"]) for p in result["failing_pull_requests"]],  # type: ignore[attr-defined]
            [(1, ["CI / build", "Boot"])],
        )
        self.assertEqual(
            [a[1].split("?")[0] for a in rest if a[0] == "api" and "/runs/" in a[1]],
            [
                "repos/o/alpha/actions/runs/7/attempts/2/jobs",
                "repos/o/alpha/actions/runs/9/attempts/1/jobs",
            ],
            "only a failing run costs a jobs read, and it reads the listed attempt",
        )
        self.assertEqual(result["unread"], [bm.CHECK_DETAIL_UNREAD])
        self.assertEqual(
            [a[a.index("--commit") + 1] for a in rest if "--commit" in a],
            ["h1"],
            "only a failed rollup costs a runs read",
        )

    def test_a_tolerated_error_with_no_null_node_still_reads_lean(self) -> None:
        page_ = attention_page([open_pr(1, check("x", "SUCCESS"))])
        answers = [
            {"data": page_, "errors": [forbidden("checkSuites")]},
            {"data": attention_page([lean_pr(1, "ERROR")])},
        ]
        result, sent, _ = self.read(answers)
        self.assertEqual([self.lean_sent(a) for a in sent], [False, True])
        self.assertEqual(
            result["failing_pull_requests"][0]["failing_checks"],  # type: ignore[index]
            ["status check rollup ERROR"],
        )

    def lean_names(self, runs: list[dict[str, object]], jobs: typing.Any = None) -> object:
        """The failing check names of one lean pull request whose rollup failed."""
        answers = [self.forbidden_full_page(), {"data": attention_page([lean_pr(1, "FAILURE")])}]
        result, _, _ = self.read(answers, {"h1": runs}, jobs)
        return [p["failing_checks"] for p in result["failing_pull_requests"]]  # type: ignore[attr-defined]

    def test_a_newer_run_of_the_same_workflow_replaces_its_failure(self) -> None:
        runs = [
            run_record("CI", "success", "2026-11-23", "new"),
            run_record("CI", "failure", "2026-11-22", "old"),
        ]
        self.assertEqual(self.lean_names(runs), [["status check rollup FAILURE"]])

    def test_a_cancelled_run_never_drops_a_failed_rollup(self) -> None:
        runs = [
            run_record("CI", "cancelled", "2026-11-23", "c"),
            run_record("Lint", "success", "2026-11-23", "l"),
        ]
        self.assertEqual(self.lean_names(runs), [["status check rollup FAILURE"]])

    def test_an_action_required_run_and_job_fail_as_the_full_read_counts_them(self) -> None:
        runs = [{**run_record("Deploy", "action_required", "2026-11-23", "d"), "databaseId": 5}]
        jobs = {5: [{"name": "approve", "conclusion": "action_required"}]}
        self.assertEqual(self.lean_names(runs, jobs), [["Deploy / approve"]])

    def test_a_failed_rollup_with_no_failing_actions_run_stays_listed(self) -> None:
        answers = [self.forbidden_full_page(), {"data": attention_page([lean_pr(1, "FAILURE")])}]
        result, _, _ = self.read(answers)
        self.assertEqual(
            result["failing_pull_requests"][0]["failing_checks"],  # type: ignore[index]
            ["status check rollup FAILURE"],
        )

    def test_a_fallback_on_page_two_rereads_that_cursor_and_keeps_page_one(self) -> None:
        answers = [
            {"data": attention_page([open_pr(1, check("compile", "FAILURE"))], more=True)},
            self.forbidden_full_page(),
            {"data": attention_page([lean_pr(2, "FAILURE")])},
        ]
        result, sent, _ = self.read(answers)
        self.assertEqual([self.lean_sent(a) for a in sent], [False, False, True])
        self.assertIn("after=c", sent[1])
        self.assertIn("after=c", sent[2])
        self.assertEqual(
            [(p["number"], p["failing_checks"]) for p in result["failing_pull_requests"]],  # type: ignore[attr-defined]
            [(1, ["compile"]), (2, ["status check rollup FAILURE"])],
        )

    def test_every_page_after_a_fallback_is_read_lean_with_no_full_retry(self) -> None:
        answers = [
            self.forbidden_full_page(more=True),
            {"data": attention_page([lean_pr(1, "SUCCESS")], more=True)},
            {"data": attention_page([lean_pr(2, "FAILURE")])},
        ]
        result, sent, _ = self.read(answers)
        self.assertEqual([self.lean_sent(a) for a in sent], [False, True, True])
        self.assertIn("after=c", sent[2])
        self.assertEqual(
            [p["number"] for p in result["failing_pull_requests"]],  # type: ignore[attr-defined]
            [2],
        )

    def test_a_readable_token_reads_full_detail_and_notes_nothing(self) -> None:
        answers = [{"data": attention_page([open_pr(1, check("compile", "FAILURE"))])}]
        result, sent, _ = self.read(answers)
        self.assertEqual([self.lean_sent(a) for a in sent], [False])
        self.assertEqual(
            [(p["number"], p["failing_checks"]) for p in result["failing_pull_requests"]],  # type: ignore[attr-defined]
            [(1, ["compile"])],
        )
        self.assertEqual(result["unread"], [])

    def test_a_forbidden_error_elsewhere_still_fails_the_read(self) -> None:
        for errors in (
            [forbidden("author")],
            [forbidden("checkSuites", "nodes", 0), {"type": "INTERNAL", "path": ["repository"]}],
            [{"message": "checkSuites went wrong", "path": ["checkSuites"]}],
        ):
            with self.subTest(errors=errors), self.assertRaises(bm.GhError):
                self.read([{"data": attention_page([open_pr(1)]), "errors": errors}])

    def test_an_unread_workflow_run_of_any_type_reads_full_and_marks_its_pull_request(self) -> None:
        path = ("statusCheckRollup", "contexts", "nodes", 0, "checkSuite", "workflowRun")
        page_ = attention_page([open_pr(1, check("compile", "FAILURE"))])
        seen: list[dict[str, object]] = []
        keyed = pr_review_checks.check_nodes

        def spy(pr: dict[str, object]) -> list[dict[str, object]]:
            seen.append(pr)
            return keyed(pr)

        with unittest.mock.patch.object(bm, "check_nodes", side_effect=spy):
            error = {**forbidden(*path), "type": "INTERNAL"}
            result, sent, _ = self.read([{"data": page_, "errors": [error]}])
        self.assertEqual([self.lean_sent(a) for a in sent], [False])
        self.assertEqual(
            [(p["number"], p["failing_checks"]) for p in result["failing_pull_requests"]],  # type: ignore[attr-defined]
            [(1, ["compile"])],
        )
        self.assertEqual(
            [pr.get(pr_review_checks.WORKFLOW_KEYS_UNAVAILABLE) for pr in seen], [True]
        )
        self.assertEqual(result["unread"], [bm.workflow_unread(1)])

    def test_an_unread_workflow_run_marks_only_its_own_page(self) -> None:
        path = ("statusCheckRollup", "contexts", "nodes", 0, "checkSuite", "workflowRun")
        first = attention_page([open_pr(1, check("compile", "FAILURE"))], more=True)
        answers = [
            {"data": first, "errors": [forbidden(*path)]},
            {"data": attention_page([open_pr(2, check("lint", "FAILURE"))])},
        ]
        seen: list[dict[str, object]] = []
        keyed = pr_review_checks.check_nodes

        def spy(pr: dict[str, object]) -> list[dict[str, object]]:
            seen.append(pr)
            return keyed(pr)

        with unittest.mock.patch.object(bm, "check_nodes", side_effect=spy):
            result, sent, _ = self.read(answers)
        self.assertEqual([self.lean_sent(a) for a in sent], [False, False])
        self.assertEqual(
            [pr.get(pr_review_checks.WORKFLOW_KEYS_UNAVAILABLE) for pr in seen], [True, None]
        )
        self.assertEqual(result["unread"], [bm.workflow_unread(1)])

    def test_an_unread_workflow_run_marks_only_the_pull_request_it_names(self) -> None:
        path = ("statusCheckRollup", "contexts", "nodes", 0, "checkSuite", "workflowRun")
        on_second = [
            "repository",
            "pullRequests",
            "nodes",
            1,
            "commits",
            "nodes",
            0,
            "commit",
            *path,
        ]
        error = {**forbidden(*path), "path": on_second}
        prs = [open_pr(1, check("compile", "FAILURE")), open_pr(2, check("lint", "FAILURE"))]
        seen: list[dict[str, object]] = []
        keyed = pr_review_checks.check_nodes

        def spy(pr: dict[str, object]) -> list[dict[str, object]]:
            seen.append(pr)
            return keyed(pr)

        with unittest.mock.patch.object(bm, "check_nodes", side_effect=spy):
            result, _, _ = self.read([{"data": attention_page(prs), "errors": [error]}])
        self.assertEqual(
            [pr.get(pr_review_checks.WORKFLOW_KEYS_UNAVAILABLE) for pr in seen], [None, True]
        )
        self.assertEqual(result["unread"], [bm.workflow_unread(2)])

    def test_an_unread_workflow_run_beside_forbidden_detail_reads_lean(self) -> None:
        path = ("statusCheckRollup", "contexts", "nodes", 0, "checkSuite", "workflowRun")
        full = self.forbidden_full_page()
        full["errors"] = [*self.FULL_ERRORS, forbidden(*path)]
        answers = [full, {"data": attention_page([lean_pr(1, "FAILURE")])}]
        result, sent, _ = self.read(answers)
        self.assertEqual([self.lean_sent(a) for a in sent], [False, True])
        self.assertEqual(result["unread"], [bm.CHECK_DETAIL_UNREAD])

    def test_a_null_node_with_no_error_still_fails_the_read(self) -> None:
        pr = open_pr(1)
        pr["commits"]["nodes"][0]["commit"]["checkSuites"] = {"nodes": [None]}  # type: ignore[index]
        with self.assertRaises(bm.GhError):
            self.read([{"data": attention_page([pr])}])

    def test_main_exits_zero_and_notes_the_unread_detail(self) -> None:
        answers = [self.forbidden_full_page(), {"data": attention_page([lean_pr(1, "FAILURE")])}]
        pending: list[typing.Any] = list(answers)

        def fake_gh(argv: list[str]) -> tuple[int, str, str]:
            payload = pending.pop(0)
            return (1 if payload.get("errors") else 0), json.dumps(payload), ""

        def graphql(
            query: str, variables: dict[str, object], tolerate: object = None
        ) -> dict[str, object]:
            if "pullRequests" in query:
                return dict(
                    gh_graphql.request(query, variables, run=fake_gh, tolerate=tolerate).data  # type: ignore[arg-type]
                )
            return page([], False, 0)

        out = io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", side_effect=graphql),
            unittest.mock.patch.object(bm, "run_gh", side_effect=quiet_rest),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha", "--format", "json"])
        self.assertEqual(code, 0)
        doc: dict[str, Any] = json.loads(out.getvalue())
        attention = doc["repositories"][0]["attention"]
        self.assertEqual([p["number"] for p in attention["failing_pull_requests"]], [1])
        self.assertEqual(attention["unread"], [bm.CHECK_DETAIL_UNREAD])
        self.assertIn(f"alpha attention: {bm.CHECK_DETAIL_UNREAD}", doc["notes"])


class BillingOptInTests(unittest.TestCase):
    def read(self, *flags: str) -> tuple[str, list[str]]:
        calls: list[list[str]] = []

        def fake(args: list[str]) -> object:
            calls.append(args)
            if args[0] == "api" and "contents" in args[1]:
                raise bm.GhError("gh: Not Found (HTTP 404)")
            if args[0] == "api" and "actions/workflows" in args[1]:
                return [{"workflows": []}]
            return {"usageItems": []} if args[0] == "api" and "usage" in args[1] else []

        out = io.StringIO()
        with (
            unittest.mock.patch.object(
                bm,
                "graphql",
                side_effect=lambda q, v, t=None: (
                    attention_page([]) if "pullRequests" in q else page([], False, 0)
                ),
            ),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
            contextlib.redirect_stdout(out),
        ):
            bm.main(["--owner", "o", "--repo", "alpha", *flags])
        return out.getvalue(), [" ".join(c) for c in calls if "billing" in " ".join(c)]

    def test_billing_is_not_read_by_default_and_prints_nothing(self) -> None:
        text, billing_calls = self.read()
        self.assertEqual(billing_calls, [])
        self.assertNotIn("illing", text)
        self.assertNotIn("Actions minutes", text)

    def test_json_billing_is_null_and_noteless_where_skipped(self) -> None:
        text, billing_calls = self.read("--format", "json")
        doc: dict[str, Any] = json.loads(text)
        self.assertEqual(billing_calls, [])
        self.assertIsNone(doc["billing"])
        self.assertEqual(doc["notes"], [])

    def test_the_flag_reads_billing_and_prints_it(self) -> None:
        text, billing_calls = self.read("--billing")
        self.assertEqual(len(billing_calls), 1)
        self.assertIn("Actions minutes", text)


class MainTests(unittest.TestCase):
    def test_main_writes_the_report_to_stdout(self) -> None:
        def fake(args: list[str]) -> object:
            if args[0] == "api" and "contents" in args[1]:
                raise bm.GhError("gh api exited 1: gh: Not Found (HTTP 404)")
            if args[0] == "api" and "commits" in args[1]:
                return []
            if args[0] == "api":
                return {"usageItems": []}
            if args[0] == "issue":
                return [issue("bug")]
            if args[0] == "run":
                return [{"name": "Running Copilot Code Review"}]
            return [{"number": 1}]

        out = io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", return_value=page([], False, 0)),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
            contextlib.redirect_stdout(out),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha", "--repo", "beta", "--days", "3"])
        self.assertEqual(code, 0)
        self.assertIn("| [alpha](https://github.com/o/alpha) |", out.getvalue())
        self.assertIn("| [beta](https://github.com/o/beta) |", out.getvalue())
        self.assertIn("| Total |", out.getvalue())

    def test_main_writes_one_json_document_for_format_json(self) -> None:
        def fake(args: list[str]) -> object:
            if args[0] == "api" and "contents" in args[1]:
                raise bm.GhError("gh api exited 1: gh: Not Found (HTTP 404)")
            if args[0] == "api" and "commits" in args[1]:
                return []
            if args[0] == "api" and args[1].startswith("/users/"):
                raise bm.GhError("billing denied")
            if args[0] == "api":
                return {}
            if args[0] == "issue":
                return [{**issue("bug"), "url": "https://github.com/o/alpha/issues/1"}]
            if args[0] == "run":
                return [{"databaseId": 5, "name": "Build", "url": "r5"}]
            return [{"number": 2, "url": "https://github.com/o/alpha/pull/2"}]

        def graphql(
            query: str, variables: dict[str, object], tolerate: object = None
        ) -> dict[str, object]:
            return attention_page([]) if "pullRequests" in query else page([], False, 0)

        out = io.StringIO()
        with (
            unittest.mock.patch.object(bm, "graphql", side_effect=graphql),
            unittest.mock.patch.object(bm, "run_gh", side_effect=fake),
            contextlib.redirect_stdout(out),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha", "--format", "json", "--billing"])
        self.assertEqual(code, 0)
        doc: dict[str, Any] = json.loads(out.getvalue())
        self.assertEqual(doc["repositories"][0]["attention"]["failing_pull_requests"], [])
        self.assertEqual(doc["totals"]["prs_merged"], 1)
        self.assertEqual(doc["billing"]["error"], "billing denied")
        self.assertIn("Billing was unavailable", doc["notes"][0])
        [repo] = doc["repositories"]
        self.assertEqual(repo["html_url"], "https://github.com/o/alpha")
        self.assertEqual(
            repo["items"]["prs_merged"][0]["html_url"], "https://github.com/o/alpha/pull/2"
        )
        self.assertEqual(repo["review"]["policy_branch"], "develop")

    def test_html_is_no_longer_a_format(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            bm.main(["--format", "html"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("invalid choice", err.getvalue())

    def test_a_failed_count_exits_one_without_a_report(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(bm, "run_gh", side_effect=bm.GhError("nope")),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bm.main(["--owner", "o", "--repo", "alpha"])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("nope", err.getvalue())

    def test_unknown_argument_is_refused(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            bm.main(["--bogus-flag"])
        self.assertNotEqual(raised.exception.code, 0)
        self.assertIn("--bogus-flag", err.getvalue())

    def test_help_exits_zero_with_usage(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            bm.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertTrue(out.getvalue().startswith("usage: backlog_metrics.py"))

    def test_registry_default_lists_only_cataloged_repositories(self) -> None:
        data: dict[str, Any] = json.loads(bm.REGISTRY.read_text(encoding="utf-8"))
        owner, names = bm.registry_defaults()
        self.assertEqual(owner, data["owner"])
        self.assertTrue(names)
        self.assertEqual(
            names, [r["name"] for r in data["repos"] if r.get("status") == "cataloged"]
        )


HELD_GH = f'#!/bin/sh\n: > "$GH_READY"\nexec sleep {5 * WAIT_SECONDS}\n'


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
class InterruptTests(unittest.TestCase):
    """A signal mid-run stops the `gh` call, prints one line, and ends the script by the signal.

    The script runs under this interpreter directly, since `uv run` would exit with a status
    rather than die by the signal. The `gh` it starts is `HELD_GH`, a stub ahead of the real one on
    PATH. The stub marks itself started and then holds the run open, so the signal lands mid-call.
    It sleeps well past the wait that checks the group, so a stub the script failed to stop fails it.
    The script leads a process group of its own, so the pre-commit hook test's harness can read
    whether its `gh` outlived it.
    """

    def interrupted(
        self, sigs: tuple[signal.Signals, ...], dead_stderr: bool = False
    ) -> tuple[subprocess.Popen[str], str]:
        """Signal the run once the stub `gh` blocks, returning the finished process and its stderr.

        With `dead_stderr`, the reader of its stderr closes just before the signal, as a Ctrl-C
        ends `tee` too. The interrupt line then meets a dead pipe, so the returned text is empty.
        """
        bin_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        gh = bin_dir / "gh"
        gh.write_text(HELD_GH, encoding="utf-8")
        gh.chmod(0o755)
        ready = bin_dir / "started"
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "GH_READY": str(ready),
            "PYTHONIOENCODING": "utf-8",
        }
        reader, writer = os.pipe() if dead_stderr else (-1, subprocess.PIPE)
        try:
            script = subprocess.Popen(
                [sys.executable, str(SCRIPTS / "backlog_metrics.py"), "--owner", "o"]
                + ["--repo", "alpha"],
                stdout=subprocess.PIPE,
                stderr=writer,
                text=True,
                encoding="utf-8",
                env=env,
                start_new_session=True,
            )
        finally:
            if dead_stderr:
                os.close(writer)
        try:
            wait_until_started(script, ready)
            if dead_stderr:
                os.close(reader)
                reader = -1
            for each in sigs:
                script.send_signal(each)
            _, stderr = script.communicate(timeout=60)
            assert_group_ended(script.pid)
        finally:
            if reader != -1:
                os.close(reader)
            end_group(script)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(script.pid, signal.SIGKILL)
        return script, stderr or ""

    @unittest.skipIf(
        signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
        "the script keeps a SIGINT it inherits as ignored, as a background job's is",
    )
    def test_a_signal_mid_run_stops_gh_and_ends_the_script_by_it(self) -> None:
        """A SIGTERM right after a SIGINT is the one `uv run` forwards, and the SIGINT decides."""
        for sigs in ((signal.SIGINT,), (signal.SIGTERM,), (signal.SIGINT, signal.SIGTERM)):
            sig = sigs[0]
            with self.subTest(signals=[s.name for s in sigs]):
                script, stderr = self.interrupted(sigs)
                self.assertEqual(-sig, script.returncode, stderr)
                self.assertEqual(f"backlog_metrics.py: interrupted by {sig.name}.\n", stderr)

    @unittest.skipIf(
        signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
        "the script keeps a SIGINT it inherits as ignored, as a background job's is",
    )
    def test_a_dead_stderr_pipe_still_ends_the_script_by_the_signal(self) -> None:
        """`script 2>&1 | tee` ends `tee` with the script, so the interrupt line meets a dead pipe.

        The write was once unsuppressed, so it raised before the signal was re-sent and the script
        exited 120 rather than dying by the signal.
        """
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                script, _ = self.interrupted((sig,), dead_stderr=True)
                self.assertEqual(-sig, script.returncode)


METADATA_BLOCK = re.compile(
    r"(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s(?P<content>(^#(| .*)$\s)+)^# ///$"
)
EXACT_PIN = re.compile(r"^(?P<name>[A-Za-z0-9._-]+)==(?P<version>[0-9][0-9A-Za-z.]*)$")


def normalized(name: str) -> str:
    """A distribution name in PEP 503's normalized form, so `ruamel.yaml` meets `ruamel-yaml`."""
    return re.sub(r"[-_.]+", "-", name).lower()


class PinTests(unittest.TestCase):
    """Every library a script resolves is pinned exactly, alike wherever it is stated.

    An open bound let an upstream release change the prose gate with no change here. So each
    dependency in a tracked script's inline block names one exact version. `METADATA_BLOCK` is
    PEP 723's own pattern for that block. Each line of `tests/requirements.txt` does the same. A
    package takes one version everywhere. Each package a pinned one requires is pinned beside it.
    So a bump that brings in a new package fails here until that package is pinned too.
    The suite runs with `tests/requirements.txt` installed, which is what lets the last case read
    each pinned version's own requirements.
    """

    REPO = SCRIPTS.parent
    REQUIREMENTS = REPO / "tests" / "requirements.txt"

    @classmethod
    def stated(cls) -> dict[str, list[str]]:
        """Each tracked script's inline dependencies, and the requirements file's lines, by path."""
        listed = subprocess.run(
            ["git", "-C", str(cls.REPO), "ls-files", "-z", "*.py"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout.split("\0")
        found: dict[str, list[str]] = {}
        for path in filter(None, listed):
            text = (cls.REPO / path).read_text(encoding="utf-8")
            for block in METADATA_BLOCK.finditer(text):
                if block["type"] != "script":
                    continue
                toml = "".join(
                    line.removeprefix("#").removeprefix(" ")
                    for line in block["content"].splitlines(True)
                )
                found[path] = tomllib.loads(toml).get("dependencies", [])
        found["tests/requirements.txt"] = [
            line.strip()
            for line in cls.REQUIREMENTS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        return found

    def test_the_scan_reaches_the_scripts_it_guards(self) -> None:
        stated = self.stated()
        for path in (
            "scripts/backlog_metrics.py",
            ".github/actions/prose-gate/prose_lint.py",
            "scripts/agent_policy.py",
            "spec/audit.py",
        ):
            self.assertIn(path, stated)
        self.assertGreaterEqual(len(stated), 10, sorted(stated))

    def test_every_dependency_is_pinned_exactly(self) -> None:
        for path, deps in self.stated().items():
            for dep in deps:
                with self.subTest(path=path, dep=dep):
                    self.assertRegex(dep, EXACT_PIN)

    def test_a_package_takes_one_version_everywhere_the_suite_included(self) -> None:
        versions: dict[str, dict[str, list[str]]] = {}
        for path, deps in self.stated().items():
            for dep in deps:
                pin = EXACT_PIN.match(dep)
                if pin:
                    name = normalized(pin["name"])
                    versions.setdefault(name, {}).setdefault(pin["version"], []).append(path)
        self.assertIn("markdown-it-py", versions)
        for name, where in versions.items():
            with self.subTest(package=name):
                self.assertEqual(1, len(where), where)
                self.assertIn("tests/requirements.txt", next(iter(where.values())))

    def test_each_package_a_pinned_one_requires_is_pinned_beside_it(self) -> None:
        """Read from the installed version, which the suite's requirements make the pinned one."""
        reached = 0
        for path, deps in self.stated().items():
            pinned = {
                normalized(pin["name"]): pin["version"]
                for pin in (EXACT_PIN.match(dep) for dep in deps)
                if pin
            }
            for name, version in pinned.items():
                with self.subTest(path=path, installed=name):
                    self.assertEqual(version, importlib.metadata.version(name))
                for req in importlib.metadata.requires(name) or []:
                    if re.search(r"\bextra\s*==", req):
                        continue
                    needed = normalized(re.split(r"[^A-Za-z0-9._-]", req, maxsplit=1)[0])
                    reached += 1
                    with self.subTest(path=path, package=name, requires=needed):
                        self.assertIn(needed, pinned)
        self.assertGreater(reached, 0)


if __name__ == "__main__":
    unittest.main()
