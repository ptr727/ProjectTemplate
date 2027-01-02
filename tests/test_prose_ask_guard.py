"""Tests for the agent-safety kit's Stop guard, run over stdin as Claude Code runs it."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

HOOK = (
    Path(__file__).resolve().parents[1]
    / "host-setup"
    / "agent-safety"
    / "claude"
    / "prose-ask-guard.py"
)
ATTENDED = "CLAUDE_CODE_SESSION_ATTENDED"

QUESTION = "holds a question"
OFFER = "an offer that needs an answer"
INPUT_COMMAND = "a `!` command that does not open the message"
TERMINAL_COMMAND = "a command for the maintainer to run outside this session"


def run_hook(
    stdin: str, attended: str | None = "1", encoding: str = "utf-8"
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != ATTENDED}
    env["PYTHONIOENCODING"] = encoding
    if attended is not None:
        env[ATTENDED] = attended
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )


class TestProseAskGuard(unittest.TestCase):
    def reason(self, message: object, attended: str | None = "1", **fields: object) -> str:
        """The block reason for one closing message, or an empty string where the turn may end."""
        data = {"hook_event_name": "Stop", "stop_hook_active": False, **fields}
        done = run_hook(json.dumps({**data, "last_assistant_message": message}), attended)
        self.assertEqual(done.returncode, 0, done.stderr)
        if not done.stdout:
            return ""
        out: dict[str, Any] = json.loads(done.stdout)
        self.assertEqual(out["decision"], "block")
        reason = out["reason"]
        assert isinstance(reason, str)
        return reason

    def assertBlocked(self, message: str, *fragments: str) -> None:
        reason = self.reason(message)
        self.assertTrue(reason, f"the turn was allowed to end: {message!r}")
        for fragment in fragments:
            self.assertIn(fragment, reason)

    def assertPasses(self, message: str) -> None:
        self.assertEqual(self.reason(message), "", message)

    def test_a_question_closing_the_message_is_blocked(self) -> None:
        for message in (
            "All checks pass.\n\nWant me to merge it?",
            "All checks pass.\n\n**Which branch is next?**",
            "All checks pass.\n\nWhich branch (the old one or the new one?)",
        ):
            with self.subTest(message=message):
                self.assertBlocked(message, QUESTION, "AskUserQuestion")

    def test_a_question_to_the_reader_is_blocked_wherever_it_sits(self) -> None:
        for message in (
            "1. Should I close the issue? I recommend yes.\n\nThe suite passes.",
            "Do you want the timeout raised?\n\n- Yes, to 30 seconds.\n- No.",
            "The fix is pushed. May I merge it? The worker is still running.",
            "Which branch should this target?\n\n- develop, the usual base.\n- main.",
            "Merge it now? I recommend yes, since the suite passes.",
            "Which branch should this target?\n\nI recommend develop.\n\nThe suite passes.",
            "1. Which branch should this target?\n   - develop.\n   - main.\n\nThe suite passes.",
        ):
            with self.subTest(message=message):
                self.assertBlocked(message, QUESTION)

    def test_a_question_to_nobody_passes_inside_a_report(self) -> None:
        for message in (
            "The reviewer checked one thing: does the parser loop? It does not.",
            "Did the reviewer approve? Yes, and the merge is done.",
            "Why did it fail?\n\n```text\nValueError: bad header\n```",
            "1. Did the lint pass?\n2. Did the tests pass?\n\nBoth did.",
        ):
            with self.subTest(message=message):
                self.assertPasses(message)

    def test_a_message_with_no_ask_passes(self) -> None:
        for message in (
            "The branch is pushed and the suite passes.",
            "I'll ask about the merge once the checks finish.",
            "See https://example.com/search?q=approve for the query.",
            "",
        ):
            with self.subTest(message=message):
                self.assertPasses(message)

    def test_an_offer_is_blocked(self) -> None:
        for message in (
            "I left the old file. Tell me if you want it deleted.",
            "Let me know whether you prefer the short name.",
            "Let me know which option you prefer.",
            "Let me know how you would like to proceed.",
            "Say the word and I'll remove it.",
            "If you\u2019d like, I can add a test.",
        ):
            with self.subTest(message=message):
                self.assertBlocked(message, OFFER, "AskUserQuestion")

    def test_a_sign_off_that_offers_nothing_passes(self) -> None:
        self.assertPasses("The fix is merged. Let me know if you hit a problem.")

    def test_code_and_quoted_text_are_not_read_for_an_ask(self) -> None:
        for message in (
            "The prompt now reads:\n\n```text\nShould I merge it?\n```",
            "The prompt now reads:\n\n> Should I merge it?",
            'The prompt now reads "Should I merge it?"',
            "The prompt now reads \u201cShould I merge it?\u201d",
            "The prompt now reads `Should I merge it?`",
            "| Prompt |\n| --- |\n| Should I merge it? |",
        ):
            with self.subTest(message=message):
                self.assertPasses(message)

    def test_an_input_line_command_that_does_not_open_the_message_is_blocked(self) -> None:
        for message in (
            "The clone is finished with.\n\n```\n! rm -r build\n```",
            "The clone is finished with.\n\n- Clean up:\n\n  ```sh\n  ! rm -r build\n  ```\n\nDone.",
            "To clean up: `! rm -r build`",
            "To finish, run `! gh auth login` here.",
            "To finish, run `!gh auth login` here.",
            "Type `! gh auth login` at the input line to sign in.",
            "Please paste `! gh auth login` into this session.",
            "To finish:\n\n```text\n! gh auth login\n```",
        ):
            with self.subTest(message=message):
                self.assertBlocked(message, INPUT_COMMAND, "opening on a fenced block")

    def test_a_message_opening_on_an_input_line_command_passes_with_its_questions(self) -> None:
        self.assertPasses(
            "```\n! rm -r build\n```\n\n1. Should I close the issue?\n\nReply once it has run."
        )

    def test_an_input_line_command_and_a_question_are_sent_one_way(self) -> None:
        """A prompt would cover the input line, so the two instructions must not both be given."""
        reason = self.reason("Clean up:\n\n```\n! rm -r build\n```\n\nShould I close the issue?")
        self.assertIn(QUESTION, reason)
        self.assertIn(INPUT_COMMAND, reason)
        self.assertNotIn("AskUserQuestion", reason)

    def test_a_terminal_command_and_a_question_are_sent_one_way(self) -> None:
        reason = self.reason("Run this:\n\n```sh\ngh auth login\n```\n\nShould I merge after?")
        self.assertIn(QUESTION, reason)
        self.assertIn("no prompt open", reason)
        self.assertNotIn("Put it through the AskUserQuestion tool now", reason)

    def test_an_input_line_command_says_where_a_terminal_command_goes(self) -> None:
        reason = self.reason(
            "Run this on the other host:\n\n```sh\nmake\n```\n\nThen here:\n\n```\n! make\n```"
        )
        self.assertIn(TERMINAL_COMMAND, reason)
        self.assertIn("each command for another terminal as a numbered list", reason)
        self.assertIn("Ask for a reply once the command has run", reason)

    def test_a_step_kept_with_the_maintainer_is_never_handed_back_to_the_agent(self) -> None:
        reason = self.reason("Run this:\n\n```sh\ngh pr merge 1 --merge\n```")
        self.assertIn("a merge, a release, or a delete, stays theirs", reason)

    def test_a_block_says_when_the_message_may_stand(self) -> None:
        self.assertIn("end the turn again as it was", self.reason("Should I merge it?"))

    def test_the_input_is_utf_8_whatever_the_locale_is(self) -> None:
        """Python reads a Windows pipe as cp1252, where a closing curly quote is not decodable."""
        for message in (
            "The title is \u201cDraft\u201d.\n\nShould I merge it?",
            "If you\u2019d like, I can add a test.",
        ):
            with self.subTest(message=message):
                stdin = json.dumps({"last_assistant_message": message}, ensure_ascii=False)
                self.assertIn("block", run_hook(stdin, encoding="cp1252").stdout)

    def test_a_command_to_run_elsewhere_is_blocked(self) -> None:
        for message in (
            "Run this in your own terminal:\n\n```sh\nsudo make install\n```",
            "Then paste this on the other host:\n```\nmake install\n```\n\nIt takes a minute.",
            "Run this in your own terminal:\n\n```sh\nsudo make install",
            "Please run `make install` in your terminal.",
            "In your terminal, run `make install`.",
            "You will have to run `make install` in your terminal.",
            "You need to run `sudo make install`.",
            "- Run `sudo make install`",
            "To install it yourself, run this:\n\n```sh\nmake install\n```",
            "The package is ready. Run `sudo make install` when you like.",
        ):
            with self.subTest(message=message):
                self.assertBlocked(message, TERMINAL_COMMAND, "AskUserQuestion")

    def test_an_example_block_passes(self) -> None:
        for message in (
            "The installer now prints:\n\n```sh\nsudo make install\n```",
            "To run it, the config holds:\n\n```json\n{}\n```",
            "The CI run failed with:\n\n```\nError: missing file\n```",
            "I run the suite with:\n\n```sh\npytest\n```",
            "The dry-run printed:\n\n```\n3 files\n```",
            "The script I used to run the suite:\n\n```sh\npytest\n```",
            "The CI job will now run:\n\n```sh\npytest\n```",
            "The ignore file now holds:\n\n```\n!keep.txt\n```",
            "I'll ask for `! sudo -v` when I reach that step.",
            "Both steps now run `make check` first.",
        ):
            with self.subTest(message=message):
                self.assertPasses(message)

    def test_a_longer_fence_holds_a_shorter_one(self) -> None:
        self.assertPasses(
            "The template reads:\n\n````markdown\n```\n! make\n```\n\nShould I merge?\n````"
        )

    def test_a_turn_already_sent_back_may_end(self) -> None:
        self.assertEqual(self.reason("Should I merge it?", stop_hook_active=True), "")

    def test_a_subagent_may_end(self) -> None:
        self.assertEqual(self.reason("Should I merge it?", agent_id="agent-1"), "")

    def test_a_main_session_named_by_agent_type_is_still_read(self) -> None:
        """A session started under an agent definition carries `agent_type` and has a maintainer."""
        self.assertTrue(self.reason("Should I merge it?", agent_type="reviewer"))

    def test_only_a_session_marked_unattended_may_end(self) -> None:
        self.assertEqual(self.reason("Should I merge it?", attended="0"), "")
        self.assertTrue(self.reason("Should I merge it?", attended=None))

    def test_running_background_work_does_not_excuse_an_ask(self) -> None:
        tasks = [{"id": "1", "type": "subagent", "status": "running", "description": "review"}]
        self.assertIn(
            "Background work still running is no reason",
            self.reason("The review is running.\n\nMay I merge after it?", background_tasks=tasks),
        )

    def test_an_unreadable_input_lets_the_turn_end(self) -> None:
        for stdin in ("", "not json", "[]", "{}", '{"last_assistant_message": 3}'):
            with self.subTest(stdin=stdin):
                done = run_hook(stdin)
                self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)

    def test_the_selftest_passes(self) -> None:
        done = subprocess.run(
            [sys.executable, str(HOOK), "--selftest"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SELFTEST PASS", done.stdout)


if __name__ == "__main__":
    unittest.main()
