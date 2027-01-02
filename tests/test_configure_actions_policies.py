#!/usr/bin/env python3
"""Exercise repo-config/configure.sh's Actions event policies: the payload contract, the live read, the apply writes, and the check.

The shell is lifted out of the file, through the helpers the other configure tests share, rather than restated here.
An edit that drops a guard therefore fails these tests.
Only `gh`, the boundary the functions call out to, is stubbed, and every case runs offline.
The stub logs each call, so a case that proves an absence, such as no write on a match, reads the log.
"""

from __future__ import annotations

import json
import shlex
import tempfile
import unittest
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401
from test_configure_archived import lift, run_bash
from test_configure_interaction import HELPERS, function

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = ROOT / "repo-config" / "actions-policies.json"
REPO = "ptr727/Fixture"
VERSION_HEADER = "-H X-GitHub-Api-Version: 2026-03-10"

PROBLEM = function("payload_problem") + function("actions_policies_problem")
LIVE = function("actions_policies_live")
VIEW = function("actions_policy_view")
POLICY_ID = function("actions_policy_id")
SETTLES = function("read_back_settles")
ATTEMPTS = int(lift(r"^readback_attempts=(\d+)$"))
DELAY = lift(r"^readback_delay=(\d+)$")
PREFLIGHT = lift(
    r"(    # The Actions event policies are validated and read here.*?\n    fi\n.*?\n    fi\n)"
    r"    # The secret plan"
)

DECLARED: dict[str, Any] = json.loads(PAYLOAD.read_text(encoding="utf-8"))[0]
NAME = DECLARED["name"]


def compact(document: object) -> str:
    """The form the script compares, compact JSON with sorted keys."""
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def entry(policy_id: int, name: str = NAME) -> dict[str, object]:
    """One list endpoint entry, which carries the id and name but never the conditions or rules."""
    return {"id": policy_id, "name": name, "enforcement": "active", "source_type": "repository"}


def listing(entries: list[dict[str, object]], total: int | None = None) -> str:
    return json.dumps(
        {"total_count": len(entries) if total is None else total, "policies": entries}
    )


def single(policy: dict[str, object], policy_id: int) -> str:
    """The single read, which echoes the conditions and rules beside server-side fields."""
    return json.dumps(
        {**policy, "id": policy_id, "target": "repository", "created_at": "2026-12-05T00:00:00Z"}
    )


def gh_stub(
    tmp: Path,
    list_body: str,
    views: dict[int, list[str]] | None = None,
    post_id: str = "99",
    put_status: int = 0,
    list_status: int = 0,
) -> str:
    """A `gh` logging each call and answering from the fixtures, one answer per read in order, the last repeating.

    The counters live in files, since a read runs in a command substitution's subshell, where a variable set is lost.
    A write drains its stdin and answers with the id the `--jq .id` it was given would print.
    """
    (tmp / "list.json").write_text(list_body, encoding="utf-8")
    for policy_id, answers in (views or {}).items():
        for position, answer in enumerate(answers):
            (tmp / f"view-{policy_id}-{position}.json").write_text(answer, encoding="utf-8")
    log = shlex.quote(str(tmp / "calls.txt"))
    base = shlex.quote(str(tmp))
    return (
        "gh() {\n"
        '  local all="$*" policy_id count\n'
        f'  printf "%s\\n" "$*" >>{log}\n'
        '  case "$*" in\n'
        f'  *--method\\ POST*) cat >/dev/null; printf "%s\\n" {shlex.quote(post_id)}; return 0 ;;\n'
        f'  *--method\\ PUT*) cat >/dev/null; if [ {put_status} -ne 0 ]; then return {put_status}; fi; policy_id="${{all##*/policies/}}"; printf "%s\\n" "${{policy_id%% *}}"; return 0 ;;\n'
        f'  */actions/policies/*) policy_id="${{all##*/policies/}}"; policy_id="${{policy_id%% *}}"\n'
        f'    count="$(cat {base}/count-$policy_id 2>/dev/null || echo 0)"\n'
        f"    if [ ! -e {base}/view-$policy_id-$count.json ]; then count=$((count - 1)); fi\n"
        f'    echo "$((count + 1))" >{base}/count-$policy_id\n'
        f"    cat {base}/view-$policy_id-$count.json ;;\n"
        f"  *--paginate*/actions/policies) cat {base}/list.json; return {list_status} ;;\n"
        "  esac\n"
        "}\n"
    )


def prelude(tmp: Path, payload: object = None) -> str:
    path = tmp / "actions-policies.json"
    path.write_text(json.dumps([DECLARED] if payload is None else payload), encoding="utf-8")
    return (
        f"repo={REPO}\nrepo_arg={REPO}\nactions_policies_file={shlex.quote(str(path))}\n"
        "actions_api_version=2026-03-10\n"
        f"readback_attempts={ATTEMPTS}\nreadback_delay=0\nFAILED=0\n{HELPERS}"
    )


class PayloadContractCase(unittest.TestCase):
    """The contract apply pre-flights before any write, so a bad payload never half-applies a repo."""

    def verdict(self, document: str | None) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "actions-policies.json"
            if document is not None:
                path.write_text(document, encoding="utf-8")
            result = run_bash(
                f"actions_policies_file={shlex.quote(str(path))}\n{PROBLEM}"
                'if why="$(actions_policies_problem)"; then echo yes; else echo "no: $why"; fi\n',
                "jq",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

    def test_the_committed_payload_meets_its_own_contract(self) -> None:
        self.assertEqual(self.verdict(PAYLOAD.read_text(encoding="utf-8")), "yes")

    def test_a_valid_second_policy_is_accepted(self) -> None:
        other = {**DECLARED, "name": "Another", "enforcement": "evaluate"}
        self.assertEqual(self.verdict(json.dumps([DECLARED, other])), "yes")

    def test_each_defect_is_refused_for_its_own_reason(self) -> None:
        no_rules = {key: value for key, value in DECLARED.items() if key != "rules"}
        for label, document, expected in (
            ("missing file", None, "was not found"),
            ("not JSON", "[", "did not parse"),
            ("an object", "{}", "not a non-empty JSON array"),
            ("an empty array", "[]", "not a non-empty JSON array"),
            ("a missing key", json.dumps([no_rules]), "exactly the keys"),
            ("an extra key", json.dumps([{**DECLARED, "id": 1}]), "exactly the keys"),
            (
                "a bad enforcement",
                json.dumps([{**DECLARED, "enforcement": "block"}]),
                "enforcement other than",
            ),
            ("an empty name", json.dumps([{**DECLARED, "name": ""}]), "empty name"),
            ("duplicate names", json.dumps([DECLARED, DECLARED]), "same name"),
        ):
            with self.subTest(label):
                out = self.verdict(document)
                self.assertTrue(out.startswith("no: "), out)
                self.assertIn(expected, out)


class LiveCase(unittest.TestCase):
    """The list read, which fails loudly rather than letting a caller compare a partial or ambiguous one."""

    def read(self, body: str, list_status: int = 0) -> tuple[str, str, int]:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            result = run_bash(
                f"{prelude(tmp)}{gh_stub(tmp, body, list_status=list_status)}{LIVE}actions_policies_live\n",
                "jq",
                "sed",
            )
            return result.stdout, result.stderr, result.returncode

    def test_a_complete_list_is_printed_compact(self) -> None:
        out, err, status = self.read(listing([entry(7)]))
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out), [entry(7)])

    def test_a_total_count_short_of_the_list_is_refused(self) -> None:
        out, err, status = self.read(listing([entry(7)], total=2))
        self.assertNotEqual(status, 0)
        self.assertIn("did not read as pages of a policies array", err)
        self.assertEqual(out, "")

    def test_every_page_is_joined_into_one_list(self) -> None:
        pages = listing([entry(7, "Stray")], total=2) + "\n" + listing([entry(9)], total=2)
        out, err, status = self.read(pages)
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out), [entry(7, "Stray"), entry(9)])

    def test_pages_short_of_the_total_are_refused(self) -> None:
        pages = listing([entry(7, "Stray")], total=3) + "\n" + listing([entry(9)], total=3)
        out, err, status = self.read(pages)
        self.assertNotEqual(status, 0)
        self.assertIn("did not read as pages of a policies array", err)
        self.assertEqual(out, "")

    def test_a_read_failing_after_one_page_is_refused(self) -> None:
        out, err, status = self.read(listing([entry(9)], total=2), list_status=1)
        self.assertNotEqual(status, 0)
        self.assertIn("Failed to read the Actions event policies", err)
        self.assertEqual(out, "")

    def test_a_page_without_a_policies_array_is_refused(self) -> None:
        missing = json.dumps({"total_count": 1})
        for label, body in (
            ("alone", missing),
            ("second", listing([entry(9)], total=1) + "\n" + missing),
        ):
            with self.subTest(label):
                out, err, status = self.read(body)
                self.assertNotEqual(status, 0)
                self.assertIn("did not read as pages of a policies array", err)
                self.assertEqual(out, "")

    def test_an_empty_read_is_refused(self) -> None:
        out, err, status = self.read("")
        self.assertNotEqual(status, 0)
        self.assertIn("did not read as pages of a policies array", err)
        self.assertEqual(out, "")

    def test_two_policies_under_one_declared_name_are_refused(self) -> None:
        out, err, status = self.read(listing([entry(7), entry(8)]))
        self.assertNotEqual(status, 0)
        self.assertIn(f"more than one policy named {NAME}", err)
        self.assertEqual(out, "")

    def test_a_duplicate_of_an_undeclared_name_is_allowed(self) -> None:
        stray = [entry(7, "Stray"), entry(8, "Stray"), entry(9)]
        out, err, status = self.read(listing(stray))
        self.assertEqual(status, 0, err)
        self.assertEqual(len(json.loads(out)), 3)


class ApplyCase(unittest.TestCase):
    """The writes: matched by name, id taken from a response or the live read, confirmed by id, and never repeated on a match."""

    def apply(
        self,
        live: list[dict[str, object]],
        views: dict[int, list[str]],
        post_id: str = "99",
        put_status: int = 0,
    ) -> tuple[str, str, int, list[str]]:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            stub = gh_stub(tmp, listing(live), views, post_id=post_id, put_status=put_status)
            result = run_bash(
                f"{prelude(tmp)}{stub}{VIEW}{POLICY_ID}{SETTLES}"
                f"{function('apply_actions_policies')}"
                f"apply_actions_policies {shlex.quote(json.dumps(live))}\n",
                "jq",
                "sed",
            )
            calls = (
                (tmp / "calls.txt").read_text(encoding="utf-8").splitlines()
                if (tmp / "calls.txt").exists()
                else []
            )
            return result.stdout, result.stderr, result.returncode, calls

    def test_an_absent_policy_is_created_and_read_back_by_the_post_id(self) -> None:
        out, err, status, calls = self.apply([], {99: [single(DECLARED, 99)]})
        self.assertEqual(status, 0, err)
        self.assertIn(f"Created the Actions event policy '{NAME}' (99)", out)
        self.assertEqual(len(calls), 2, calls)
        self.assertIn(f"--method POST {VERSION_HEADER} repos/{REPO}/actions/policies", calls[0])
        self.assertIn("--jq .id", calls[0])
        self.assertEqual(calls[1], f"api {VERSION_HEADER} repos/{REPO}/actions/policies/99")

    def test_an_unconfirmed_create_says_to_check_first(self) -> None:
        stale = single({**DECLARED, "enforcement": "evaluate"}, 99)
        _out, err, status, calls = self.apply([], {99: [stale]})
        self.assertNotEqual(status, 0)
        self.assertIn("so the create is unconfirmed", err)
        self.assertIn("check", err)
        self.assertIn("do not apply again until check shows the policy", err)
        self.assertIn("would create it twice", err)
        self.assertEqual(len(calls), 1 + ATTEMPTS, calls)

    def test_a_create_that_reads_back_late_is_confirmed(self) -> None:
        stale = single({**DECLARED, "enforcement": "evaluate"}, 99)
        _out, err, status, calls = self.apply([], {99: [stale, single(DECLARED, 99)]})
        self.assertEqual(status, 0, err)
        self.assertEqual(len(calls), 3, calls)

    def test_a_differing_policy_is_updated_by_the_listed_id_and_read_back(self) -> None:
        drifted = single({**DECLARED, "enforcement": "evaluate"}, 77)
        out, err, status, calls = self.apply([entry(77)], {77: [drifted, single(DECLARED, 77)]})
        self.assertEqual(status, 0, err)
        self.assertIn(f"Updated the Actions event policy '{NAME}' (77)", out)
        self.assertEqual(len(calls), 3, calls)
        self.assertEqual(calls[0], f"api {VERSION_HEADER} repos/{REPO}/actions/policies/77")
        self.assertIn(f"--method PUT {VERSION_HEADER} repos/{REPO}/actions/policies/77", calls[1])
        self.assertIn("--jq .id", calls[1])
        self.assertEqual(calls[2], calls[0])
        self.assertFalse(any("--method POST" in call for call in calls), calls)

    def test_a_matching_policy_writes_nothing_and_reads_nothing_back(self) -> None:
        out, err, status, calls = self.apply([entry(77)], {77: [single(DECLARED, 77)]})
        self.assertEqual(status, 0, err)
        self.assertIn("already matches", out)
        self.assertEqual(calls, [f"api {VERSION_HEADER} repos/{REPO}/actions/policies/77"])

    def test_a_refused_update_stops_the_run(self) -> None:
        drifted = single({**DECLARED, "enforcement": "evaluate"}, 77)
        _out, err, status, calls = self.apply([entry(77)], {77: [drifted]}, put_status=1)
        self.assertNotEqual(status, 0)
        self.assertIn(f"Failed to update the Actions event policy '{NAME}' (77)", err)
        self.assertEqual(len(calls), 2, calls)

    def test_an_update_that_never_reads_back_is_unconfirmed(self) -> None:
        drifted = single({**DECLARED, "enforcement": "evaluate"}, 77)
        _out, err, status, _ = self.apply([entry(77)], {77: [drifted]})
        self.assertNotEqual(status, 0)
        self.assertIn("so the write is unconfirmed", err)
        self.assertIn("run apply again either way", err)

    def test_an_undeclared_policy_is_never_touched(self) -> None:
        _out, err, status, calls = self.apply(
            [entry(5, "Stray"), entry(77)], {77: [single(DECLARED, 77)]}
        )
        self.assertEqual(status, 0, err)
        self.assertEqual(len(calls), 1, calls)
        self.assertNotIn("/5", calls[0])


class CheckCase(unittest.TestCase):
    """The check: each declared policy must exist and match, and an undeclared one is a warning rather than a failure."""

    def check(self, live: list[dict[str, object]], views: dict[int, list[str]]) -> tuple[str, int]:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            stub = gh_stub(tmp, listing(live), views)
            result = run_bash(
                f"{prelude(tmp)}{stub}{PROBLEM}{LIVE}{VIEW}{POLICY_ID}{function('check_actions_policies')}"
                "check_actions_policies\necho FAILED=$FAILED\n",
                "jq",
                "sed",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout, int(result.stdout.rsplit("FAILED=", 1)[1])

    def test_a_matching_policy_passes_whatever_order_the_live_keys_come_in(self) -> None:
        reordered: dict[str, Any] = json.loads(single(DECLARED, 77))
        reordered["conditions"] = {
            "workflow_path": {
                "exclude": [],
                "include": DECLARED["conditions"]["workflow_path"]["include"],
            }
        }
        out, failed = self.check([entry(77)], {77: [json.dumps(reordered)]})
        self.assertEqual(failed, 0, out)
        self.assertIn(f"ok   Actions event policy '{NAME}' matches", out)

    def test_a_missing_policy_fails(self) -> None:
        out, failed = self.check([], {})
        self.assertEqual(failed, 1, out)
        self.assertIn(f"FAIL Actions event policy '{NAME}' is missing", out)

    def test_a_mismatched_policy_fails_showing_both_forms(self) -> None:
        drifted = {**DECLARED, "enforcement": "evaluate"}
        out, failed = self.check([entry(77)], {77: [single(drifted, 77)]})
        self.assertEqual(failed, 1, out)
        self.assertIn(f"FAIL Actions event policy '{NAME}' = ", out)
        self.assertIn('"enforcement":"evaluate"', out)

    def test_an_undeclared_policy_warns_without_failing(self) -> None:
        out, failed = self.check([entry(5, "Stray"), entry(77)], {77: [single(DECLARED, 77)]})
        self.assertEqual(failed, 0, out)
        self.assertIn("WARN Actions event policy 'Stray' is not declared", out)


class ReadBackArgumentsCase(unittest.TestCase):
    """read_back_settles hands its trailing arguments to the read function, which is how apply reads back one policy by id."""

    def test_a_trailing_argument_reaches_the_read_function(self) -> None:
        result = run_bash(
            "readback_attempts=1\nreadback_delay=0\n"
            f'reader() {{ echo "read $*"; }}\n{SETTLES}'
            'if read_back_settles reader "read 77 extra" 77 extra; then echo "settled=$settled"; else echo "unsettled=$settled"; fi\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "settled=read 77 extra")


class ReadBackDelayCase(unittest.TestCase):
    """read_back_settles sleeps the script's own delay between two reads, and never after the last one."""

    def sleeps(self, settles_on: int) -> list[str]:
        """The argument of each sleep, for a reader that answers the wanted value from its settles_on-th read."""
        with tempfile.TemporaryDirectory() as tmp:
            reads = shlex.quote(str(Path(tmp) / "reads"))
            result = run_bash(
                f"readback_attempts={ATTEMPTS}\nreadback_delay={DELAY}\n"
                'sleep() { echo "slept $*"; }\n'
                f'reader() {{ echo x >>{reads}; if [ "$(grep -c x {reads})" -ge {settles_on} ]; then echo new; else echo old; fi; }}\n'
                f'{SETTLES}if read_back_settles reader new; then echo "settled"; else echo "unsettled"; fi\n'
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        *slept, verdict = result.stdout.splitlines()
        self.assertEqual(verdict, "settled" if settles_on <= ATTEMPTS else "unsettled")
        return slept

    def test_each_retry_waits_the_delay_first(self) -> None:
        self.assertGreater(int(DELAY), 0)
        for settles_on in range(1, ATTEMPTS + 2):
            with self.subTest(settles_on=settles_on):
                waits = min(settles_on, ATTEMPTS) - 1
                self.assertEqual(self.sleeps(settles_on), [f"slept {DELAY}"] * waits)


class WiringCase(unittest.TestCase):
    """The pre-flight call site, which decides that a bad payload or an unusable read stops apply before any write."""

    def preflight(
        self,
        payload: object = None,
        gh: str | None = None,
        live: list[dict[str, object]] | None = None,
    ) -> tuple[str, str, int]:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            stub = (
                gh
                if gh is not None
                else gh_stub(tmp, listing(live if live is not None else [entry(7)]))
            )
            script = (
                f"{prelude(tmp, payload)}{stub}{PROBLEM}{LIVE}"
                "cmd_apply() {\n    local why policies_live\n"
                f"{PREFLIGHT}"
                '    echo "reached-the-writes with $policies_live"\n}\ncmd_apply\n'
            )
            result = run_bash(script, "jq", "sed")
            return result.stdout, result.stderr, result.returncode

    def test_a_payload_outside_its_contract_aborts_before_any_write(self) -> None:
        out, err, status = self.preflight(payload=[])
        self.assertNotEqual(status, 0)
        self.assertIn("not a non-empty JSON array. Aborting before any write", err)
        self.assertNotIn("reached-the-writes", out)

    def test_a_failed_live_read_aborts_before_any_write(self) -> None:
        out, err, status = self.preflight(gh="gh() { return 1; }\n")
        self.assertNotEqual(status, 0)
        self.assertIn("Failed to read the Actions event policies", err)
        self.assertIn("Aborting before any write", err)
        self.assertNotIn("reached-the-writes", out)

    def test_a_duplicate_declared_name_aborts_before_any_write(self) -> None:
        out, err, status = self.preflight(live=[entry(7), entry(8)])
        self.assertNotEqual(status, 0)
        self.assertIn("more than one policy named", err)
        self.assertIn("Aborting before any write", err)
        self.assertNotIn("reached-the-writes", out)

    def test_the_live_read_is_handed_on_to_the_writes(self) -> None:
        out, err, status = self.preflight(live=[entry(7)])
        self.assertEqual(status, 0, err)
        self.assertIn("reached-the-writes with ", out)
        self.assertEqual(json.loads(out.split("reached-the-writes with ", 1)[1]), [entry(7)])


if __name__ == "__main__":
    unittest.main()
