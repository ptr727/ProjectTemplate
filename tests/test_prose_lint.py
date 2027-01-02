#!/usr/bin/env python3
"""Drive every prose_lint gate against input it must reject.

Each case reintroduces a fault and asserts the gate objects to it, because a gate nobody has watched
fail is a gate nobody knows works. Where a case covers a table, it reads the live table rather than
restating it. This is because a proof that restates the gated data proves only that the function
runs.

Run as `uv run --no-project --with-requirements tests/requirements.txt python tests/test_prose_lint.py`,
or under `-m unittest discover -s tests` the same way.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import hashlib
import http.client
import importlib.util
import io
import json
import locale
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from email.message import Message
from pathlib import Path
from types import FrameType
from typing import Any, ClassVar
from unittest import mock

import no_live_gh  # noqa: F401
from fake_child import FakeChild, deliver, signal_as_called
from host_capability import bash_or_skip
from runner_commands import FORGING_LINES, FORGING_NAMES, ORDINARY_LINES, forged_lines
from test_hub_fetch_run import InterruptExitCases
from test_pre_commit_hook import assert_group_ended, end_group, wait_until_started
from workflow_steps import job_texts, step_script, yaml_step, yaml_value

try:
    import resource  # POSIX only, absent on Windows entirely rather than merely restricted
except ImportError:
    resource = None  # type: ignore[assignment]

PROSE_LINT_SCRIPT = Path(__file__).resolve().parents[1] / ".github/actions/prose-gate/prose_lint.py"
sys.path.insert(0, str(PROSE_LINT_SCRIPT.parent))
import prose_lint
from pygments.lexers import get_all_lexers

REPO = Path(__file__).resolve().parent.parent
COMMENT_AND_DOC_STYLE_SKILL = REPO / ".agents" / "skills" / "comment-and-doc-style" / "SKILL.md"
PROSE_GATE_ACTION = REPO / ".github" / "actions" / "prose-gate" / "action.yml"
VALIDATE_TASK_WORKFLOW = REPO / ".github" / "workflows" / "validate-task.yml"
FLEET_LABELS = REPO / "repo-config" / "labels.json"


def run_prose_gate_action(root: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    """Run the composite action's own script body against `root`, as a runner would.

    The script is read out of the action rather than restated. So a case proves what the action does
    rather than what this module believes it does.
    """
    env = (
        dict(os.environ)
        | {
            "BASE": "HEAD",
            "GITHUB_ACTION_PATH": str(PROSE_GATE_ACTION.parent),
            "PATHS": ".",
        }
        | extra
    )
    return run_gate_steps(root, env)


def run_gate_steps(root: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the action's locate step, then its check step on the locate step's outputs.

    The check step reads its path and pin only from those outputs, so running it alone would
    prove a wiring the action does not have.
    """
    if shutil.which("uv") is None:
        raise unittest.SkipTest("the action runs the gate through uv")
    bash = bash_or_skip()
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "output"
        output.write_text("", encoding="utf-8")
        located = subprocess.run(
            [bash, "-c", step_script(PROSE_GATE_ACTION, "Locate gate step")],
            cwd=root,
            env=env | {"GITHUB_OUTPUT": str(output)},
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        if located.returncode != 0:
            return located
        outputs = dict(
            line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines()
        )
    step_env = env | {
        "GATE_PATH": outputs["path"],
        "ACTION_REPOSITORY": outputs["repository"],
        "ACTION_REF": outputs["ref"],
    }
    return subprocess.run(
        [bash, "-c", step_script(PROSE_GATE_ACTION, "Check prose step")],
        cwd=root,
        env=step_env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def run_comments_label_step(live: str | None, payload: str) -> tuple[str, str, str, list[str]]:
    """Run the workflow's own label-reading step against a stub gh.

    Returns the exit code, the step output written, the log, and the arguments gh received.

    `live` is what the stub prints as the label names, and None makes the read fail.
    """
    script = step_script(VALIDATE_TASK_WORKFLOW, "Read comments label step")
    with tempfile.TemporaryDirectory() as scratch:
        stub = Path(scratch) / "gh"
        if live is None:
            stub.write_text("#!/bin/sh\necho 'HTTP 403: denied' >&2\nexit 1\n", encoding="utf-8")
        else:
            (Path(scratch) / "labels").write_text(live, encoding="utf-8")
            stub.write_text(
                f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{scratch}/args'\ncat '{scratch}/labels'\n",
                encoding="utf-8",
            )
        stub.chmod(0o755)
        output = Path(scratch) / "output"
        env = os.environ | {
            "GITHUB_OUTPUT": str(output),
            "LABELS_PATH": "repos/example/widget/issues/7/labels",
            "PATH": f"{scratch}{os.pathsep}{os.environ['PATH']}",
            "PAYLOAD_LABELED": payload,
        }
        result = subprocess.run(
            [bash_or_skip(), "-c", script],
            env=env,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        written = output.read_text(encoding="utf-8").strip() if output.exists() else ""
        args = Path(scratch) / "args"
        called = args.read_text(encoding="utf-8").split("\n") if args.exists() else []
    return str(result.returncode), written, result.stdout + result.stderr, called


def run_comment_stand_down_step(
    model: str, facts: dict[str, str], cwd: Path | None = None
) -> tuple[str, str, str]:
    """Run the workflow's own stand-down step with the caller's model and the event's facts.

    `cwd` is the checkout the step reads a promotion branch's ancestry in. Returns the exit code,
    the step output written, and the log.
    """
    script = step_script(VALIDATE_TASK_WORKFLOW, "Resolve comment stand-down step")
    with tempfile.TemporaryDirectory() as scratch:
        output = Path(scratch) / "output"
        env = (
            os.environ
            | {
                "BASE_REF": "",
                "DEFAULT_BRANCH": "main",
                "HEAD_REF": "",
                "HEAD_REPOSITORY": "",
                "HEAD_SHA": "",
                "REPOSITORY": "example/widget",
            }
            | facts
            | {"GITHUB_OUTPUT": str(output), "WORKFLOW_MODEL": model}
        )
        result = subprocess.run(
            [bash_or_skip(), "-c", script],
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        written = output.read_text(encoding="utf-8").strip() if output.exists() else ""
    return str(result.returncode), written, result.stdout + result.stderr


# Bait assembled from two literals, so this module never holds the pattern it feeds the gate.
# A file full of rejected input would otherwise report itself.
DUP = "the " + "the"
SPLICE_BAIT = "It runs on push; " + "it gates the merge"
# Attribute values whose repetition is correct authoring, assembled for the same reason.
DUP_CLASS = "gallery " + "gallery-cols-1"
DUP_REL = "nofollow " + "nofollow-ugc"

# The gate reads this file, so a bait path is assembled rather than written.
# A literal would be a finding in the very file that defines the rule.
# This file already takes that approach for non-ASCII, which it writes as escapes.
# `adalovelace` is a constructed account name, never an account on any machine here.
BAIT_USER = "adalovelace"

NIX_HOME = f"/home/{BAIT_USER}"

MAC_HOME = f"/Users/{BAIT_USER}"

WIN_HOME = f"C:\\Users\\{BAIT_USER}"

# Writes U+014D, whose UTF-8 encoding cp1252 has no mapping for, which is the whole of the bait.
UNMAPPABLE_SNIPPET = "import sys\nsys.stdout.buffer.write('\\u014d'.encode('utf-8'))\n"


@contextlib.contextmanager
def locale_patched_as_cp1252() -> Iterator[None]:
    """Report cp1252 from every locale accessor this interpreter defines, for the block's duration.

    Which accessor a text-mode pipe consults has moved between releases, so both are patched
    rather than the test guessing which one this interpreter reads.
    """
    with contextlib.ExitStack() as stack:
        for name in ("getencoding", "getpreferredencoding"):
            if hasattr(locale, name):
                stack.enter_context(mock.patch.object(locale, name, return_value="cp1252"))
        yield


@functools.cache
def locale_patch_bites() -> bool:
    """Whether patching the locale actually changes how a text-mode pipe decodes, on this host.

    UTF-8 mode decodes as UTF-8 whatever the locale says, so no patch can reach the decoder there.
    That is the documented workaround for the very defect these cases cover. A container started
    with no LANG enables it on its own, so it is an ordinary host rather than an exotic one.
    Measuring it beats reading `sys.flags.utf8_mode`, which answers only one of the several ways an
    interpreter arrives at a UTF-8 default.

    On Windows the pipe decodes in a reader thread, whose UnicodeDecodeError never reaches this
    thread, so the thread's own exception hook records it too.

    Measured once, since answering it spawns an interpreter.
    """
    raised: list[type[BaseException]] = []
    with (
        locale_patched_as_cp1252(),
        mock.patch.object(threading, "excepthook", lambda args: raised.append(args.exc_type)),
    ):
        try:
            # Naming no encoding is the whole of the probe, so a sweep must never fix this call.
            subprocess.run(
                [sys.executable, "-c", UNMAPPABLE_SNIPPET],
                capture_output=True,
                text=True,
                check=False,
            )
        except UnicodeDecodeError:
            return True
    return any(issubclass(kind, UnicodeDecodeError) for kind in raised)


@functools.cache
def carry_module() -> Any:
    """The carry script, loaded by path, since its directory also holds a `prose_lint.py`."""
    if (loaded := sys.modules.get("carry")) is not None:
        return loaded
    spec = importlib.util.spec_from_file_location("carry", REPO / "scripts" / "carry.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["carry"] = module
    spec.loader.exec_module(module)
    return module


class BaitCase(unittest.TestCase):
    """Base for cases that write a crafted file and read back what the gate says about it."""

    BAIT = "Two things. Here."
    RUN_ON = "One thing happens. Another thing happens."

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def kinds(self, text: str, rules: set[str], name: str = "bait.md") -> list[str]:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return [kind for _, kind, _ in prose_lint.check_file(path, rules)]

    def flag(self, name: str, text: str) -> list[str]:
        """Both comment kinds, so a case cannot pass by asking for the rule it does not test."""
        return self.kinds(text, {"comment-wrap", "comment-case"}, name=name)

    def comments(self, name: str, text: str) -> list[tuple[int, str, bool]]:
        """Each comment line the extractor finds, as its line, its text, and whether it leads."""
        units, _fenced, _plain = prose_lint.extract(Path(name), text)
        kinds = ("comment", "doc", "markup")
        return [(n.number, n.text, n.leading) for u in units if u.kind in kinds for n in u.lines]

    def sentence_of(self, words: int) -> str:
        return " ".join(["word"] * words) + "."

    def found_md(self, text: str) -> list[tuple[int, str]]:
        return self.found(text, "bait.md")

    def over_md(self, n: int = 6) -> str:
        return " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP + n))

    def words(self, count: int) -> str:
        return " ".join(["word"] * count)

    def over(self) -> str:
        return self.words(prose_lint.SENTENCE_WORD_CAP + 1) + "."

    def at_cap(self) -> str:
        return self.words(prose_lint.SENTENCE_WORD_CAP) + "."

    def found(
        self, text: str, name: str = "bait.md", allowed: set[int] | None = None
    ) -> list[tuple[int, str]]:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        found = prose_lint.check_file(path, {"sentence-length"}, allowed=allowed)
        return [(n, kind) for n, kind, _ in found]


class TestCharsetRule(BaitCase):
    """The `charset` and `charset-unknown` rules, and the tier tables they read."""

    def skill_setup(self) -> None:
        self.doc = COMMENT_AND_DOC_STYLE_SKILL.read_text(encoding="utf-8")
        section = re.search(r"^## Character set$(.*?)^## ", self.doc, re.MULTILINE | re.DOTALL)
        if section is None:
            self.fail("the Character set heading moved, so the parse is blind")
        self.section = section.group(1)

    def tier_codepoints(self, label: str) -> set[int]:
        """Codepoints named in one tier's bullet, read out of the rule text itself."""
        m = re.search(
            rf"^- \*\*Tier {label},(.*?)(?=^- \*\*)", self.section, re.MULTILINE | re.DOTALL
        )
        if m is None:
            self.fail(f"the Tier {label} bullet moved, so the parse is blind")
        codepoints: list[str] = re.findall(r"U\+([0-9A-Fa-f]{4})", m.group(1))
        return {int(h, 16) for h in codepoints}

    def test_every_tier_one_character_is_always_caught(self) -> None:
        """Tier 1 carries no meaning its ASCII form loses, so context never excuses it."""
        for ch, fix in prose_lint.TIER1.items():
            with self.subTest(codepoint=f"U+{ord(ch):04X}", fix=fix):
                self.assertEqual(["charset"], self.kinds(f"left {ch} right\n", {"charset"}))
                self.assertEqual(["charset"], self.kinds(f"8 {ch} 9\n", {"charset"}))

    def test_a_tab_separates_an_operator_from_its_neighbor(self) -> None:
        """Any whitespace, not only a literal space, sits between an operator and its figure."""
        for gap in (" ", "\t", "  "):
            with self.subTest(gap=repr(gap)):
                self.assertEqual(
                    [], self.kinds(f"threshold{gap}{chr(0x2264)}{gap}35\n", {"charset"})
                )

    def test_every_tier_two_character_turns_on_its_neighbors(self) -> None:
        """The same operator is the range it describes next to a figure, and prose between words."""
        for ch in prose_lint.TIER2:
            with self.subTest(codepoint=f"U+{ord(ch):04X}"):
                self.assertEqual([], self.kinds(f"threshold {ch} 35 units\n", {"charset"}))
                self.assertEqual([], self.kinds(f"0 {ch} x\n", {"charset"}))
                self.assertEqual(
                    ["charset"], self.kinds(f"the check {ch} the threshold\n", {"charset"})
                )

    def test_a_tier_two_operator_passes_beside_a_number_wearing_marks(self) -> None:
        """A sign, a point, a currency or percent sign, a bracket, or emphasis hides no number."""
        after = (
            "-5 C",
            "+5",
            "\u22125",
            ".5",
            "-.5",
            "**5**",
            "*5*",
            "_5_",
            "__-5 apples__",
            "$5",
            "-$5",
            "\\$5",
            "\u20ac5",
            "(5)",
            "[5]",
            "(\\$5)",
            "\\[5\\]",
            "(-$.5 each)",
            "**(\u00b15)**",
            "(\u03c0)",
        )
        before = (
            "**5**",
            "*5*",
            "_-5_",
            "5%",
            "**5%**",
            "5\u20ac",
            "(5)",
            "[5]",
            "(-5)",
            "(\u22125)",
            "($1,000.50)",
            "**(5)**",
            "_(5)_",
            "-(.5)",
            "(\\$5)",
            "\\[5\\]",
            "5\\%",
            "\\*5\\*",
        )
        for ch in prose_lint.TIER2:
            for number in after:
                with self.subTest(codepoint=f"U+{ord(ch):04X}", after=ascii(number)):
                    self.assertEqual([], self.kinds(f"A value {ch} {number} today\n", {"charset"}))
            for number in before:
                with self.subTest(codepoint=f"U+{ord(ch):04X}", before=ascii(number)):
                    self.assertEqual([], self.kinds(f"At {number} {ch} the limit\n", {"charset"}))
                    self.assertEqual([], self.kinds(f"{number} {ch} the limit\n", {"charset"}))
                    self.assertEqual([], self.kinds(f"|{number} {ch} x|\n", {"charset"}))

    def test_a_mark_beside_a_tier_two_operator_is_no_number_alone(self) -> None:
        """The marks a number wears admit nothing around a word, and nor does a digit past one."""
        le = "\u2264"
        for text in (
            f"The check {le} -limit",
            f"The check {le} **limit**",
            f"The check {le} (limit 5)",
            f"The check {le} $limit",
            f"The check {le} ... 5",
            f"The check {le} - 5",
            f"The check {le} [^1]",
            f"The **check** {le} the limit",
            f"The (check) {le} the limit",
            f"The check (v5) {le} the limit",
            f"The check[^1] {le} the limit",
            f"The check[0] {le} the limit",
            f"The check(5) {le} the limit",
            f"The **check**[5] {le} the limit",
            f"The *check*(5) {le} the limit",
            f"The check_(5) {le} the limit",
            f"The `check`(5) {le} the limit",
            f"The check.[5] {le} the limit",
            f"The {{check}}[5] {le} the limit",
            f"The check\\[5\\] {le} the limit",
            f"The [check](https://example.com/5) {le} the limit",
            f"The [5](5) {le} the limit",
            f"1) {le} the limit",
            f"1. {le} the limit",
            f"| 5 | {le} | the limit |",
        ):
            with self.subTest(text=ascii(text)):
                self.assertEqual(["charset"], self.kinds(f"{text}\n", {"charset"}))

    def test_a_tier_two_operator_passes_beside_a_code_span_holding_a_number(self) -> None:
        """A number in a span is the operator's neighbor, as the same number outside one is."""
        for ch in prose_lint.TIER2:
            for number in (
                "5",
                "-5",
                "\u22125",
                ".5",
                "$1,000.50",
                "5%",
                "1.2.3",
                "5-10",
                "\u03c0",
            ):
                for span in (f"`{number}`", f"`` {number} ``", f"**`{number}`**", f"(`{number}`)"):
                    with self.subTest(codepoint=f"U+{ord(ch):04X}", span=ascii(span)):
                        for text in (
                            f"A value {ch} {span} today",
                            f"At {span} {ch} the limit",
                            f"> - {span} {ch} the limit",
                            f"| a |\n| - |\n| {span} {ch} the limit |",
                        ):
                            self.assertEqual([], self.kinds(f"{text}\n", {"charset"}))
        for text in ("The limit \u2264 `\n5` today", "At `5\n` \u2264 the limit"):
            with self.subTest(text=ascii(text)):
                self.assertEqual([], self.kinds(f"{text}\n", {"charset"}))

    def test_a_tier_two_operator_beside_any_other_code_span_is_reported(self) -> None:
        """A span counts only where it holds a number alone, and an unpaired backtick is no span."""
        le = "\u2264"
        for content in ("limit", "v5", "x5", "5 mA", "5mA", "5/10", "5 - 3", "0x1F", "-", le, " "):
            for text in (f"The check {le} `{content}` today", f"The `{content}` {le} the limit"):
                with self.subTest(text=ascii(text)):
                    self.assertEqual(["charset"], self.kinds(f"{text}\n", {"charset"}))
        for text in (
            f"The check {le} `5 today",
            f"The check {le} \\`5` today",
            f"The check {le} ``5` today",
            f"The `5` check {le} the `5` limit",
            f"The check {le} `limit` 5",
            f"The [check](`5`) {le} the limit",
            f"| 5 | {le} | `5` |",
            f"---\ntitle: the check {le} `5`\n---",
        ):
            with self.subTest(text=ascii(text)):
                self.assertEqual(["charset"], self.kinds(f"{text}\n", {"charset"}))

    def test_a_number_in_a_code_span_is_read_by_no_other_rule(self) -> None:
        """Only the charset rules see the digit, so two such spans are no repeated word."""
        self.assertEqual([], self.kinds("Set `5` `5` here.\n", {"dupword"}))
        self.assertEqual(["dupword"], self.kinds("Set 5 5 here.\n", {"dupword"}))

    def test_every_tier_three_character_is_left_alone(self) -> None:
        """A unit symbol whose ASCII form would be a lie is kept in prose and in a table alike."""
        for ch in prose_lint.TIER3:
            with self.subTest(codepoint=f"U+{ord(ch):04X}"):
                self.assertEqual([], self.kinds(f"reads 35 {ch} today\n", {"charset"}))
                self.assertEqual([], self.kinds(f"the {ch} value\n", {"charset"}))

    def test_either_ohm_symbol_passes_and_is_named_by_the_skill(self) -> None:
        """Unicode normalization turns U+2126 into U+03A9, so a line keeps passing through it."""
        self.skill_setup()
        rules = {"charset", "charset-unknown"}
        for ohm in ("\u03a9", "\u2126"):
            with self.subTest(codepoint=f"U+{ord(ohm):04X}"):
                self.assertEqual([], self.kinds(f"A 10 k{ohm} pull-up.\n", rules))
                self.assertIn(ord(ohm), self.tier_codepoints("3"))

    def test_almost_equal_is_a_tier_two_operator(self) -> None:
        """It passes beside a figure, and between words it takes the ASCII form the skill lists."""
        self.skill_setup()
        rules = {"charset", "charset-unknown"}
        self.assertEqual([], self.kinds("It draws \u2248 5 mA.\n", rules))
        self.assertEqual(["charset"], self.kinds("the draw \u2248 the limit\n", rules))
        self.assertEqual("~", prose_lint.TIER2["\u2248"])
        self.assertIn(0x2248, self.tier_codepoints("2"))

    def test_an_unclassified_character_is_reported_not_passed(self) -> None:
        """A gate that allows whatever it does not recognize stops gating as the set grows."""
        unknown = chr(0x2603)
        self.assertNotIn(unknown, prose_lint.TIER1)
        self.assertNotIn(unknown, prose_lint.TIER2)
        self.assertNotIn(unknown, prose_lint.TIER3)
        self.assertEqual(
            ["charset-unknown"], self.kinds(f"a {unknown} here\n", {"charset-unknown"})
        )

    def test_an_unclassified_character_names_where_to_classify_it(self) -> None:
        """The message names the skill section and the tables a tier is classified in."""
        path = self.tmp / "bait.md"
        path.write_text(f"a {chr(0x2603)} here\n", encoding="utf-8")
        [(_, kind, message)] = prose_lint.check_file(path, {"charset-unknown"})
        self.assertEqual("charset-unknown", kind)
        self.assertIn('the comment-and-doc-style skill\'s "Character set" section', message)
        self.assertIn("prose-gate.json's charset tiers", message)
        self.assertIn("classify it in ptr727/ProjectTemplate:", message)
        self.assertNotIn("GOVERNANCE.md", message)

    def test_a_latin_letter_in_a_recorded_name_is_left_alone(self) -> None:
        """Folding a name's letter to ASCII records a different name, so no tier rule reports it."""
        rules = {"charset", "charset-unknown"}
        line = "- b2 Zo\u00eb: married 1702 Ren\u00e9 M\u00fcller\n"
        self.assertEqual([], self.kinds(line, rules))
        for text in ("\u00c5se", "\u0141\u00f3d\u017a", "Rene\u0301", "o\u0323\u0301 here"):
            with self.subTest(text=text):
                self.assertEqual([], self.kinds(f"{text}\n", rules))

    def test_a_letter_outside_the_latin_subset_is_still_reported(self) -> None:
        """The gate accepts only a Latin letter, so another script or a styled form is reported."""
        rules = {"charset", "charset-unknown"}
        for ch in ("\u0430", "\u03bf", "\u02bc", "\u00aa", "\uff41", "\ufb01", "\u2090"):
            with self.subTest(codepoint=f"U+{ord(ch):04X}"):
                self.assertEqual(["charset-unknown"], self.kinds(f"p{ch}ss here\n", rules))

    def test_another_script_in_a_code_string_is_reported_raw_and_passes_as_escapes(self) -> None:
        """Test data is written as escapes, which the program reads as the same string."""
        rules = {"charset", "charset-unknown"}
        raw = "\u6e2c\u8a66"
        escaped = raw.encode("unicode_escape").decode("ascii")
        for name, line in (("bait.py", 'NAME = "{}"\n'), ("bait.cs", 'var name = "{}";\n')):
            with self.subTest(name):
                self.assertEqual(
                    ["charset-unknown"] * len(raw), self.kinds(line.format(raw), rules, name)
                )
                self.assertEqual([], self.kinds(line.format(escaped), rules, name))

    def test_a_latin_named_symbol_is_still_reported(self) -> None:
        """A Latin name alone is not a letter, so a symbol carrying one is reported, not passed."""
        self.assertEqual(
            ["charset-unknown"],
            self.kinds("a \u271d here\n", {"charset", "charset-unknown"}),
        )

    def test_a_callout_marker_is_admitted_alone_or_with_variation_selector_16(self) -> None:
        """Tier 4 admits the documented emoji markers, each bare or followed by VARIATION SELECTOR-16."""
        rules = {"charset", "charset-unknown"}
        documented = {0x26A0, 0x2139, 0x2705, 0x274C, 0x1F4DD, 0x1F4A1}
        self.assertEqual(documented, {ord(ch) for ch in prose_lint.TIER4})
        for ch in prose_lint.TIER4:
            with self.subTest(codepoint=f"U+{ord(ch):04X}"):
                self.assertEqual([], self.kinds(f"> {ch} **Note:** text\n", rules))
                self.assertEqual([], self.kinds(f"> {ch}\ufe0f **Note:** text\n", rules))

    def test_the_reported_warning_pair_is_admitted(self) -> None:
        """The pair that rendered as a finding in the original report now passes."""
        line = "> \u26a0\ufe0f **Warning:** Example callout.\n"
        self.assertEqual([], self.kinds(line, {"charset", "charset-unknown"}))

    def test_a_non_callout_emoji_is_still_reported_even_with_variation_selector_16(self) -> None:
        """Only the fixed set is admitted, so any other emoji flags, selector or not."""
        rules = {"charset", "charset-unknown"}
        for ch in ("\U0001f680", "\u2764", "\u2728", "\u2603"):
            with self.subTest(codepoint=f"U+{ord(ch):04X}"):
                self.assertNotIn(ch, prose_lint.TIER4)
                self.assertEqual(["charset-unknown"], self.kinds(f"a {ch} here\n", rules))
                self.assertEqual(
                    ["charset-unknown", "charset-unknown"],
                    self.kinds(f"a {ch}\ufe0f here\n", rules),
                )

    def test_a_marker_opening_a_comment_or_line_is_not_a_lowercase_letter(self) -> None:
        """U+2139 is category Ll, yet a marker opening a comment is no lowercase sentence start."""
        info = chr(0x2139)
        self.assertTrue(info.islower())
        self.assertFalse(prose_lint.starts_lowercase(f"{info}\ufe0f Run setup first."))
        self.assertTrue(prose_lint.starts_lowercase("run setup first."))

    def test_a_marker_opening_a_line_is_no_continuation_or_lowercase_start(self) -> None:
        """Each caller of the lowercase test treats a marker as a sentence start, end to end."""
        info = chr(0x2139)
        comment_rules = {"comment-wrap", "comment-case"}
        for opener in (info, f"{info}\ufe0f"):
            with self.subTest(opener=opener):
                self.assertEqual(
                    [],
                    self.kinds(
                        f"# A sentence that keeps\n# {opener} Run setup first.\n",
                        comment_rules,
                        "bait.py",
                    ),
                )
                self.assertEqual(
                    [], self.kinds(f"# {opener} Run setup first.\n", comment_rules, "bait.py")
                )
                self.assertEqual(
                    [],
                    self.kinds(
                        f"A sentence that keeps\n{opener} Run setup first.\n", {"sentence-split"}
                    ),
                )
        self.assertEqual(
            ["comment-wrap"],
            self.kinds("# A sentence that keeps\n# going on.\n", comment_rules, "bait.py"),
        )
        self.assertEqual(
            ["sentence-split"],
            self.kinds("A sentence that keeps\ngoing on.\n", {"sentence-split"}),
        )

    def test_a_stray_variation_selector_16_is_still_reported(self) -> None:
        """The selector is admitted only directly after a marker, never alone or after a gap."""
        rules = {"charset", "charset-unknown"}
        marker = chr(0x26A0)
        for text in (
            "stray \ufe0f here",
            f"{marker} \ufe0f here",
            f"{marker}\ufe0f\ufe0f here",
            "\ufe0f" + marker + " here",
        ):
            with self.subTest(text=text):
                self.assertEqual(["charset-unknown"], self.kinds(f"{text}\n", rules))

    def test_a_mark_that_spells_no_name_is_still_reported(self) -> None:
        """A mark that is no diacritic, or that no Latin letter carries, is reported, not passed."""
        rules = {"charset", "charset-unknown"}
        for text in (
            "a \u0301 here",
            "\u0301 here",
            "3\u0301 here",
            "\u0436\u0301 here",
            "pass\ufe0f word",
            "a\U000e0100 b",
            "a\u034fb",
            "a\u0941 here",
        ):
            with self.subTest(text=text):
                self.assertIn("charset-unknown", self.kinds(f"{text}\n", rules))

    def test_tier_one_typography_beside_a_name_is_still_reported(self) -> None:
        """Accepting a name's letters leaves the typography around it a finding."""
        self.assertEqual(
            ["charset"],
            self.kinds("Ren\u00e9 M\u00fcller \u2014 married\n", {"charset", "charset-unknown"}),
        )

    def test_keys_are_single_non_ascii_characters(self) -> None:
        """A key is a substitution target, so an ASCII key would flag text that is already fine."""
        for label, table in (
            ("1", prose_lint.TIER1),
            ("2", prose_lint.TIER2),
            ("3", prose_lint.TIER3),
        ):
            for ch in table:
                with self.subTest(tier=label, codepoint=f"U+{ord(ch):04X}"):
                    self.assertEqual(1, len(ch))
                    self.assertFalse(ch.isascii())

    def test_replacements_are_printable_ascii(self) -> None:
        """The suggested form has to be typeable.

        `isprintable` rather than a codepoint floor: DEL and the Unicode format characters sit
        above 32 and are just as invisible in a diff. Applied to the replacements only, since the
        keys are non-ASCII by construction and two of them (U+00A0, U+2011) are not printable.
        """
        for label, table in (("1", prose_lint.TIER1), ("2", prose_lint.TIER2)):
            for ch, fix in table.items():
                with self.subTest(tier=label, codepoint=f"U+{ord(ch):04X}", fix=fix):
                    self.assertTrue(fix.isascii())
                    self.assertTrue(fix.isprintable())

    def test_the_source_carries_no_literal_non_ascii(self) -> None:
        """The table is written as escapes.

        A literal curly quote or U+00A0 in this module's own source is invisible in a diff. The file
        is scanned by the rule it implements, so a literal would make it self-flagging.
        """
        for path in (REPO / "scripts" / "prose_lint.py", Path(__file__)):
            with self.subTest(source=path.name):
                bad = [
                    f"U+{ord(c):04X}" for c in path.read_text(encoding="utf-8") if not c.isascii()
                ]
                self.assertEqual([], bad)

    def test_each_tier_covers_a_plausible_number_of_characters(self) -> None:
        """A table that shrank to nothing would satisfy every case above by having no entries."""
        for label, table, floor in (
            ("1", prose_lint.TIER1, 12),
            ("2", prose_lint.TIER2, 8),
            ("3", prose_lint.TIER3, 7),
        ):
            with self.subTest(tier=label):
                self.assertGreaterEqual(len(table), floor)

    def test_every_tier_names_a_plausible_number_of_characters(self) -> None:
        """A tier bullet that stopped parsing would make every case below it pass vacuously."""
        self.skill_setup()
        for label, floor in (("1", 10), ("2", 8), ("3", 7)):
            with self.subTest(tier=label):
                self.assertGreaterEqual(len(self.tier_codepoints(label)), floor)

    def test_tier_one_and_two_are_in_the_gate_tables(self) -> None:
        self.skill_setup()
        for label, table in (("1", prose_lint.TIER1), ("2", prose_lint.TIER2)):
            for cp in sorted(self.tier_codepoints(label)):
                with self.subTest(tier=label, codepoint=f"U+{cp:04X}"):
                    self.assertIn(chr(cp), table)

    def test_tier_three_is_allowed_rather_than_replaced(self) -> None:
        """A tier-3 symbol in a replacement table would flag the character the rule protects."""
        self.skill_setup()
        for cp in sorted(self.tier_codepoints("3")):
            with self.subTest(codepoint=f"U+{cp:04X}"):
                self.assertIn(chr(cp), prose_lint.TIER3)
                self.assertNotIn(chr(cp), prose_lint.TIER1)
                self.assertNotIn(chr(cp), prose_lint.TIER2)

    def test_tier_four_markers_are_exactly_the_skill_text(self) -> None:
        """The markers the rule text names, less the selector it admits, are the gate's set."""
        self.skill_setup()
        m = re.search(r"^- \*\*Tier 4,(.*?)(?=^- \*\*)", self.section, re.MULTILINE | re.DOTALL)
        if m is None:
            self.fail("the Tier 4 bullet moved, so the parse is blind")
        codepoints: list[str] = re.findall(r"U\+([0-9A-Fa-f]{4,6})\b", m.group(1))
        named = {int(h, 16) for h in codepoints}
        named.discard(ord(prose_lint.VARIATION_SELECTOR_16))
        self.assertEqual(named, {ord(ch) for ch in prose_lint.TIER4})

    def test_the_tiers_do_not_overlap(self) -> None:
        self.skill_setup()
        t1, t2, t3 = set(prose_lint.TIER1), set(prose_lint.TIER2), set(prose_lint.TIER3)
        t4 = set(prose_lint.TIER4)
        self.assertEqual(set(), t1 & t2)
        self.assertEqual(set(), t1 & t3)
        self.assertEqual(set(), t2 & t3)
        self.assertEqual(set(), t4 & (t1 | t2 | t3))

    def test_a_markdown_code_span_is_read_as_quoted_data_like_a_fence(self) -> None:
        """A string quoted verbatim keeps its bytes inside a code span, and outside one it flags.

        The tier-2 case has no figure beside it, so only the span admits it.
        """
        rules = {"charset", "charset-unknown"}
        for quoted, kinds in (
            ("\u00abr0\u00bb", ["charset-unknown", "charset-unknown"]),
            ("Issued by Example \u00b7 Jan", ["charset"]),
            ("left \u2014 right", ["charset"]),
        ):
            with self.subTest(quoted=quoted):
                self.assertEqual([], self.kinds(f"The page printed `{quoted}`.\n", rules))
                self.assertEqual([], self.kinds(f"```text\n{quoted}\n```\n", rules))
                self.assertEqual(kinds, self.kinds(f"The page printed {quoted}.\n", rules))
                self.assertEqual(kinds, self.kinds(f"`ok` then {quoted} then `ok`.\n", rules))

    def test_a_code_span_in_a_table_cell_is_read_as_quoted_data(self) -> None:
        """A cell's span is blanked within the cell, so the next cell is still read."""
        rules = {"charset", "charset-unknown"}
        head = "| a | b |\n| - | - |\n"
        self.assertEqual([], self.kinds(f"{head}| `\u00ab` | plain |\n", rules))
        self.assertEqual(["charset-unknown"], self.kinds(f"{head}| `x` | \u00ab |\n", rules))

    def test_a_wrapped_or_double_backtick_span_hides_only_its_own_text(self) -> None:
        """A span is paired the way Markdown pairs it, so the text after it is still read.

        Pairing backticks one line at a time took a wrapped span's closer for an opener, and hid
        the prose between it and the next span.
        """
        rules = {"charset", "charset-unknown"}
        dash = "\u2014"
        for text in (
            f"See `git remote\nget-url` {dash} then `x`.\n",
            f"See ``a ` b`` {dash} then `x`.\n",
            f"See \\` {dash} then `x`.\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(["charset"], self.kinds(text, rules))
        self.assertEqual([], self.kinds("See `git remote\nget-\u00ab` here.\n", rules))
        self.assertEqual([], self.kinds("See ``a ` \u00ab`` here.\n", rules))

    def test_a_table_row_is_emptied_once_so_text_between_two_spans_is_read(self) -> None:
        """Each cell's token maps the whole row, and emptying twice ate the text between spans."""
        head = "| a | b |\n| --- | --- |\n"
        self.assertEqual(
            ["charset-unknown"],
            self.kinds(f"{head}| `x` \u00ab `y` | z |\n", {"charset", "charset-unknown"}),
        )
        self.assertEqual(["semicolon"], self.kinds(f"{head}| `x`; then `y` | z |\n", {"semicolon"}))
        self.assertEqual(["dash"], self.kinds(f"{head}| `x` - `y` | z |\n", {"dash"}))

    def test_a_backtick_outside_an_inline_token_quotes_nothing(self) -> None:
        """Front matter and an HTML block hold no code span, so each line there is read whole."""
        rules = {"charset", "charset-unknown"}
        for text in (
            "---\ndescription: ids like `\u00ab`\n---\n\nBody.\n",
            "<div>\nids like `\u00ab`\n</div>\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(["charset-unknown"], self.kinds(text, rules))

    def test_a_backtick_outside_markdown_quotes_nothing(self) -> None:
        """Outside Markdown a backtick is structural, so a code line is read whole."""
        rules = {"charset", "charset-unknown"}
        self.assertEqual(
            ["charset-unknown"], self.kinds("#!/bin/sh\n# ids like `\u00ab`\n", rules, "a.sh")
        )


class TestSemicolonRule(BaitCase):
    """The `semicolon` rule on Markdown prose units."""

    def test_a_semicolon_inside_one_token_joins_no_clause(self) -> None:
        """`TL;DR` holds its semicolon between word characters, so neither fix applies to it."""
        for text in (
            "> **TL;DR**: Short summary here.\n",
            "A plain sentence with TL;DR inside it.\n",
            "TL;DR, it runs on push, always.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, {"semicolon"}))

    def test_an_unspaced_semicolon_is_read_as_one_token_but_an_entity_is_not(self) -> None:
        """The gate reads the token shape, so an unspaced clause break passes as `TL;DR` does.

        An HTML entity's closing semicolon sits between word characters too, and is still reported.
        """
        self.assertEqual([], self.kinds("It runs;it stops.\n", {"semicolon"}))
        for text in ("A word&mdash;another.\n", "A word&#8212;another.\n", "A&#x2014;b.\n"):
            with self.subTest(text=text.strip()):
                self.assertEqual(["semicolon"], self.kinds(text, {"semicolon"}))

    def test_a_wrapped_code_span_hides_no_splice_after_it(self) -> None:
        """A span is paired as Markdown pairs it, so its closer opens nothing on the next line."""
        text = "See `git remote\nget-url` then; it runs, then `x`.\n"
        self.assertEqual(["semicolon"], self.kinds(text, {"semicolon"}))
        text = "See `git remote\nget-url` then - it runs, then `x`.\n"
        self.assertEqual(["dash"], self.kinds(text, {"dash"}))

    def test_a_code_span_in_a_label_reads_as_one_word(self) -> None:
        """A blanked span counts as one label word, so a three-word label keeps its exemption."""
        for text in (
            "Inputs: a, b, and c; `out` read paths: d and e.\n",
            "Inputs: a, b, and c; ``out`` read paths: d and e.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, {"semicolon"}))

    def test_a_double_backtick_span_outside_an_inline_token_hides_its_code(self) -> None:
        """Front matter pairs a span line by line with the same pattern, a backtick run included."""
        text = "---\ndescription: Run ``a;b c`` or ``a; b`` first.\n---\n\nBody.\n"
        self.assertEqual([], self.kinds(text, {"semicolon"}))

    def test_a_code_span_outside_an_inline_token_still_hides_its_code(self) -> None:
        """Front matter and an HTML block hold code the prose rules skip, paired line by line."""
        for text in (
            "---\ndescription: Run `a; b` or `c - d` first.\n---\n\nBody.\n",
            "<details>\n<summary>Run `a; b` or `c - d`</summary>\n</details>\n",
        ):
            with self.subTest(text=text):
                self.assertEqual([], self.kinds(text, {"semicolon", "dash"}))

    def test_a_semicolon_with_a_space_beside_it_is_still_a_splice(self) -> None:
        """Only a word character on both sides makes one token, so a spaced splice still flags."""
        for text in (
            "TL;DR it runs; it stops.\n",
            "It runs ;it stops.\n",
            "It runs;\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(["semicolon"], self.kinds(text, {"semicolon"}))

    def test_a_splice_is_flagged(self) -> None:
        self.assertEqual(["semicolon"], self.kinds(f"{SPLICE_BAIT}.\n", {"semicolon"}))

    def test_a_quoted_counter_example_is_exempt_in_markdown(self) -> None:
        """A rule that states its counter-example quotes the construction it bans."""
        self.assertEqual([], self.kinds(f'Recast "{SPLICE_BAIT}" as two.\n', {"semicolon"}))

    def test_a_list_semicolon_is_not_a_splice(self) -> None:
        self.assertEqual([], self.kinds("Inputs: a, b, and c; outputs: d and e.\n", {"semicolon"}))

    def test_a_fenced_block_is_skipped(self) -> None:
        self.assertEqual([], self.kinds("```sh\nrun; it exits\n```\n", {"semicolon"}))

    def test_any_prose_semicolon_is_flagged(self) -> None:
        """The rule bans the construction, so the default is to flag rather than to detect a subset."""
        self.assertEqual(["semicolon"], self.kinds(f"{SPLICE_BAIT}.\n", {"semicolon"}))

    def test_the_imperative_splice_the_old_pattern_missed_is_caught(self) -> None:
        """A pronoun-keyed pattern found 170 of 493, and this shape was the documented gap."""
        self.assertEqual(
            ["semicolon"], self.kinds("Delegate exploration; keep synthesis.\n", {"semicolon"})
        )

    def test_a_list_that_already_carries_commas_keeps_its_semicolon(self) -> None:
        self.assertEqual([], self.kinds("Inputs: a, b, and c; outputs: d and e.\n", {"semicolon"}))

    def test_a_splice_whose_clause_carries_a_comma_is_still_a_splice(self) -> None:
        """A comma earlier on the line is not a list, so it cannot excuse the semicolon."""
        self.assertEqual(
            ["semicolon"],
            self.kinds("It runs on push, always; it gates the merge.\n", {"semicolon"}),
        )

    def test_a_list_whose_commas_fall_in_a_later_item_keeps_its_semicolons(self) -> None:
        """The comma qualifies the list, so reading it positionally split one series in two."""
        self.assertEqual(
            [],
            self.kinds(
                "It exists; it covers each target, and excludes the rest; it runs.\n", {"semicolon"}
            ),
        )

    def test_a_table_row_judges_each_cell_alone(self) -> None:
        """A row is a record of fields, so one column's comma cannot excuse another's semicolon."""
        table = "| A | B | C |\n| --- | --- | --- |\n| S1 | it runs; it gates | D1, D2 |\n"
        self.assertEqual(["semicolon"], self.kinds(table, {"semicolon"}))

    def test_an_escaped_pipe_stays_inside_its_cell(self) -> None:
        """An escaped pipe ends no cell, as in the parser, so the comma still excuses the list."""
        table = "| A | B |\n| --- | --- |\n| x | red, green \\| blue; cyan; teal |\n"
        self.assertEqual([], self.kinds(table, {"semicolon"}))

    def test_an_escaped_pipe_in_a_blockquoted_row_stays_inside_its_cell(self) -> None:
        self.assertEqual(
            [], self.kinds("> | x | red, green \\| blue; cyan; teal |\n", {"semicolon"})
        )

    def test_a_pipe_inside_a_code_span_still_ends_its_cell(self) -> None:
        """The parser ends a cell at a pipe inside a code span, so the comma before it excuses nothing."""
        table = "| A | B | C |\n| --- | --- | --- |\n| x | a, b `c|d` e; f; g | z |\n"
        self.assertEqual(["semicolon"] * 2, self.kinds(table, {"semicolon"}))

    def test_an_unpaired_quote_does_not_pair_with_a_later_cell(self) -> None:
        """An inch mark in one cell would blank every cell up to the next quote mark."""
        table = '| A | B | C |\n| --- | --- | --- |\n| 2" pipe | a; b; c | "x" |\n'
        self.assertEqual(["semicolon"] * 2, self.kinds(table, {"semicolon"}))

    def test_a_quotation_inside_one_cell_is_still_blanked(self) -> None:
        table = '| A | B |\n| --- | --- |\n| x | say "a; b" now |\n'
        self.assertEqual([], self.kinds(table, {"semicolon"}))

    def test_a_bullet_label_colon_does_not_announce_a_list(self) -> None:
        """`- **Label**:` opens the bullet, the same construct the label dash is exempted for."""
        self.assertEqual(
            ["semicolon"],
            self.kinds("- **Async**: avoid blocking calls; use await, always\n", {"semicolon"}),
        )

    def test_a_colon_in_an_earlier_sentence_does_not_exempt_a_later_splice(self) -> None:
        """The exemption belongs to the sentence, not the bullet, and the two were unrelated.

        Read over the whole bullet, an enumeration in one sentence excused every semicolon after it.
        So the gate went silent across 120 semicolons in the docs it exists to check.
        """
        self.assertEqual(
            ["semicolon"],
            self.kinds(
                "- **A rule.** The evidence is three things, and each matters: the first, the second, "
                f"and the third. {SPLICE_BAIT}.\n",
                {"semicolon"},
            ),
        )

    def test_a_sentence_closing_inside_emphasis_or_a_bracket_still_ends(self) -> None:
        """`.**` and `.)` end a sentence, and reading a bare `. ` joined a whole bullet into one."""
        for opener in ("- **A label: with a list, of two.**", "A label (with a list, of two.)"):
            with self.subTest(opener=opener):
                self.assertEqual(
                    ["semicolon"], self.kinds(f"{opener} {SPLICE_BAIT}.\n", {"semicolon"})
                )

    def test_a_series_in_one_sentence_does_not_exempt_the_next(self) -> None:
        """The second-separator arm is scoped the same way, a series belonging to its sentence."""
        self.assertEqual(
            ["semicolon"],
            self.kinds(
                "It covers each target, and excludes the rest; it runs on push; it gates. "
                f"{SPLICE_BAIT}.\n",
                {"semicolon"},
            ),
        )

    def test_a_colon_that_explains_does_not_exempt_a_lone_semicolon(self) -> None:
        """A colon and a comma once exempted any one semicolon after them, joining two clauses.

        No structure tells an explanatory colon from a list colon, so a lone semicolon needs a
        labeled item on each side of it. The colon arm let all four through.
        """
        for text in (
            (
                "The gate runs once, at merge: it reads the head, the base, and the label; "
                "the result stays on the pull request.\n"
            ),
            (
                "Match the heading style: title case with short bind words (a, an, the, of); "
                "hyphenated compounds capitalize both parts.\n"
            ),
            (
                "- **Python** (the script profile): lint, format, and type check; "
                "format-on-save and import organization via the formatter.\n"
            ),
            (
                "The gate runs once, at merge: it reads, checks, and records the label; "
                "outputs: d and e.\n"
            ),
        ):
            with self.subTest(text=text.split(":")[0]):
                self.assertEqual(["semicolon"], self.kinds(text, {"semicolon"}))

    def test_a_lone_semicolon_between_labeled_items_keeps_its_place(self) -> None:
        """A label marks a two-item list, in emphasis or code, or as a dotted or slashed name."""
        for text in (
            "Inputs: a, b, and c; **Outputs**: d and e.\n",
            "Inputs: a, b, and c; **Outputs:** d and e.\n",
            "Inputs: a, b, and c; `out` paths: d and e.\n",
            "Guarantees: D1.1 holds, always; D1.2: the gate runs.\n",
            "Inputs: a, b, and c; read/write paths: d and e.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, {"semicolon"}))

    def test_a_list_marker_is_not_part_of_the_first_label(self) -> None:
        """A plain label opening a list item labels it, whichever marker opens the item."""
        for marker in ("-", "*", "+", "1.", "1)", "> -"):
            with self.subTest(marker=marker):
                self.assertEqual(
                    [], self.kinds(f"{marker} Inputs: a, b; outputs: c and d.\n", {"semicolon"})
                )

    def test_a_lone_semicolon_needs_a_label_on_each_side(self) -> None:
        """A labeled pair still needs a colon and a comma, and these shapes are not labels."""
        for text in (
            "It runs on push, always; outputs: d and e.\n",
            "Inputs: a; outputs: b.\n",
            "Inputs: a, b, and c; the four word label: d and e.\n",
            'Inputs: a, b; it says "stop": the run halts.\n',
            "Inputs: a, b; e.g. this one: the run halts.\n",
            "Inputs: a, b; see /tmp: the run halts.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(["semicolon"], self.kinds(text, {"semicolon"}))

    def test_a_bullet_label_colon_inside_the_emphasis_is_the_same_opener(self) -> None:
        """`- **D3:**` and `- **D3**:` are one construct, and only one spelling was stripped."""
        self.assertEqual(
            ["semicolon"],
            self.kinds(
                "- **D3:** each run builds one branch, so it classifies the version directly; the "
                "gate literal, the expression, and the config all name the same branch.\n",
                {"semicolon"},
            ),
        )

    def test_every_marker_and_bold_spelling_opens_the_bullet_the_same_way(self) -> None:
        """One bullet gets one verdict, whichever marker and strong emphasis spell its label.

        The stripper kept its own narrower marker set and read only `**`. So `+`, `1)`, `__`, and
        `***` left the label announcing a list and exempted the splice after it.
        """
        labels = (
            "**Inputs**:",
            "**Inputs:**",
            "__Inputs__:",
            "__Inputs:__",
            "***Inputs***:",
            "***Inputs:***",
            "___Inputs___:",
            "___Inputs:___",
            "**_Inputs_**:",
            "**_Inputs:_**",
            "__*Inputs*__:",
            "__*Inputs:*__",
            "_**Inputs**_:",
            "_**Inputs:**_",
            "*__Inputs__*:",
        )
        for marker in ("-", "*", "+", "1.", "1)", "12.", "12)", "> -"):
            for label in labels:
                with self.subTest(marker=marker, label=label):
                    self.assertEqual(
                        ["semicolon"],
                        self.kinds(
                            f"{marker} {label} a, b; **Outputs**: c and d.\n", {"semicolon"}
                        ),
                    )

    def test_an_unmarked_or_mismatched_label_is_not_stripped(self) -> None:
        """Without a list marker, or with mismatched emphasis, the label still announces a list."""
        for text in (
            "**Inputs**: a, b; **Outputs**: c and d.\n",
            "- **Inputs__: a, b; **Outputs**: c and d.\n",
            "- __Inputs**: a, b; **Outputs**: c and d.\n",
            "- _**Inputs**: a, b; **Outputs**: c and d.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, {"semicolon"}))

    def test_a_blockquoted_bullet_label_colon_does_not_announce_a_list(self) -> None:
        """A callout's `>` is structure, so its bullet is judged as the same bullet unquoted."""
        for text in (
            "- **Label**: one, two; three\n",
            "> - **Label**: one, two; three\n",
            ">- **Label**: one, two; three\n",
            "> > - **Label**: one, two; three\n",
            "> 1. **Label:** one, two; three\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(["semicolon"], self.kinds(text, {"semicolon"}))

    def test_a_blockquoted_line_keeps_the_exemptions_it_has_unquoted(self) -> None:
        """Only the prefix is blanked, so a list in a callout keeps its semicolons."""
        self.assertEqual(
            [], self.kinds("> Inputs: a, b, and c; outputs: d and e.\n", {"semicolon"})
        )

    def test_a_blockquoted_table_row_judges_each_cell_alone(self) -> None:
        """A row inside a callout is still a record of fields rather than one sentence.

        Read whole, the first cell's colon and the last cell's comma made the row a list.
        """
        for text in (
            "| S1: x | it runs; it gates | D1, D2 |\n",
            "> | S1: x | it runs; it gates | D1, D2 |\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(["semicolon"], self.kinds(text, {"semicolon"}))

    def test_an_abbreviation_does_not_end_a_sentence(self) -> None:
        """Splitting at `e.g.` cuts a list in half and flags the separator the exemption protects."""
        self.assertEqual(
            [],
            self.kinds(
                "Pinned by path: a script; a hook (e.g. a shebang); a config, as written.\n",
                {"semicolon"},
            ),
        )

    def test_prose_rules_do_not_reach_code_files(self) -> None:
        """A shell script carries statement separators, not prose, until comments can be extracted."""
        for name in ("bait.sh", "bait.py", "bait.yml"):
            with self.subTest(name=name):
                self.assertEqual(
                    [], self.kinds("a=1; b=2; it runs\n", {"semicolon", "dash"}, name=name)
                )


class TestDashRule(BaitCase):
    """The `dash` rule on Markdown prose units."""

    def test_a_clause_break_is_flagged(self) -> None:
        self.assertEqual(
            ["dash"], self.kinds("It is capability, not permission - a token is not.\n", {"dash"})
        )

    def test_a_paired_aside_is_flagged_at_both_ends(self) -> None:
        self.assertEqual(
            ["dash", "dash"], self.kinds("The router - a thin file - holds the map.\n", {"dash"})
        )

    def test_a_label_separator_is_exempt(self) -> None:
        """`- **Label** - explanation` is structurally a colon and the shape every bullet uses."""
        self.assertEqual([], self.kinds("- **Bug** - wrong behavior, missing coverage\n", {"dash"}))

    def test_an_ordered_label_separator_is_exempt(self) -> None:
        """A numbered definition list is the same construct as a bulleted one."""
        self.assertEqual([], self.kinds("1. **Audit** - check it statically\n", {"dash"}))
        self.assertEqual(["dash"], self.kinds("2. **Test** - trace it - and probe it\n", {"dash"}))

    def test_a_later_dash_on_a_label_line_still_counts(self) -> None:
        """Exempting the separator must not exempt the rest of the line."""
        self.assertEqual(
            ["dash"], self.kinds("- **Bug** - wrong behavior - and worse besides\n", {"dash"})
        )

    def test_every_marker_and_bold_spelling_exempts_the_label_separator(self) -> None:
        """One bullet gets one verdict, whichever marker and strong emphasis spell its label.

        The exemption kept its own narrower marker set and read only `**`. So `+`, `1)`, `__`, and
        `***` reported the separator the `-` and `**` spelling of the same bullet did not.
        """
        labels = (
            "**Bug**",
            "**Bug:**",
            "**Bug**:",
            "__Bug__",
            "__Bug:__",
            "***Bug***",
            "___Bug___",
            "**_Bug_**",
            "__*Bug*__",
            "_**Bug**_",
            "*__Bug__*",
        )
        for marker in ("-", "*", "+", "1.", "1)", "12.", "12)", "> -"):
            for label in labels:
                with self.subTest(marker=marker, label=label):
                    self.assertEqual(
                        [], self.kinds(f"{marker} {label} - wrong behavior\n", {"dash"})
                    )
                    self.assertEqual(
                        ["dash"],
                        self.kinds(f"{marker} {label} - wrong behavior - and worse\n", {"dash"}),
                    )

    def test_an_unmarked_or_mismatched_label_separator_still_counts(self) -> None:
        """Without a list marker, or with mismatched emphasis, the dash is a clause break."""
        for text in (
            "**Bug** - wrong behavior\n",
            "- **Bug__ - wrong behavior\n",
            "- __Bug** - wrong behavior\n",
            "- _**Bug** - wrong behavior\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(["dash"], self.kinds(text, {"dash"}))

    def test_compound_words_and_ranges_are_left_alone(self) -> None:
        for text in (
            "A well-named must-pair input.\n",
            "Sections D1 - D9 apply.\n",
            "- a plain list item\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, {"dash"}))

    def test_a_blockquoted_list_marker_is_not_a_dash(self) -> None:
        """A callout's bullet sits behind `>`, which is structure rather than a word the dash follows."""
        for text in (
            "- Refer to X.\n",
            "  - Nested item.\n",
            "> - Refer to X.\n",
            ">- Refer to X.\n",
            "> > - Refer to X.\n",
            ">> - Refer to X.\n",
            "  >   - Nested in a callout.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, {"dash"}))

    def test_a_dash_in_a_blockquoted_line_still_counts(self) -> None:
        """Only the prefix is structure, so the prose after it is judged as it is anywhere else."""
        for text in (
            "> - Refer to X - and to Y.\n",
            "> > - Refer to X - and to Y.\n",
            ">> - Refer to X - and to Y.\n",
            "> A callout sentence - with a clause break.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(["dash"], self.kinds(text, {"dash"}))

    def test_a_blockquoted_label_separator_is_exempt(self) -> None:
        """The label construct reads the same inside a callout as outside one."""
        self.assertEqual([], self.kinds("> - **Bug** - wrong behavior\n", {"dash"}))
        self.assertEqual(
            ["dash"], self.kinds("> - **Bug** - wrong behavior - and worse\n", {"dash"})
        )


class TestDupwordRule(BaitCase):
    """The `dupword` rule on Markdown prose and on comment units."""

    def test_every_allowlist_entry_is_permitted(self) -> None:
        for phrase in prose_lint.DUP_ALLOW:
            with self.subTest(phrase=phrase):
                self.assertEqual(
                    [], self.kinds(f"A case where {phrase} reads correctly.\n", {"dupword"})
                )

    def test_a_repetition_outside_the_allowlist_is_flagged(self) -> None:
        """`the the` was in the allowlist while a comment claimed it was flagged."""
        self.assertEqual(["dupword"], self.kinds(f"{DUP} thing\n", {"dupword"}))

    def test_a_word_joining_character_does_not_start_a_repetition(self) -> None:
        """ "either/or or" is a phrase followed by a conjunction, not a doubled word."""
        self.assertEqual([], self.kinds("either/or or must-pair inputs\n", {"dupword"}))
        self.assertEqual([], self.kinds("a must-pair pair of inputs\n", {"dupword"}))

    def test_a_repetition_in_a_comment_is_flagged_in_every_syntax(self) -> None:
        """Narrowing the rule to comments has to leave it enforcing in all of them."""
        for name, comment in (
            ("bait.py", f"# {DUP.capitalize()} thing."),
            ("bait.sh", f"# {DUP.capitalize()} thing."),
            ("bait.yml", f"# {DUP.capitalize()} thing."),
            ("bait.cs", f"// {DUP.capitalize()} thing."),
            ("bait.cs", f"/* {DUP.capitalize()} thing. */"),
            ("bait.html", f"<!-- {DUP.capitalize()} thing. -->"),
        ):
            with self.subTest(file=name, comment=comment):
                self.assertEqual(["dupword"], self.kinds(f"{comment}\n", {"dupword"}, name=name))

    def test_a_trailing_comment_is_read_and_the_code_before_it_is_not(self) -> None:
        """The comment is prose wherever it sits on the line, and the statement stays code."""
        self.assertEqual(
            ["dupword"],
            self.kinds(f"x = 1  # {DUP.capitalize()} thing.\n", {"dupword"}, name="bait.py"),
        )

    def test_code_is_not_prose_outside_markdown(self) -> None:
        """A repeated token in code is the author's, and often the only spelling that works.

        The class attribute is the reported case: two class names sharing a prefix is how CSS is
        written. Also, `rel`, `srcset` and `data-*` all take value lists with the same shape.
        """
        for name, line in (
            ("bait.html", f'<div class="{DUP_CLASS}">'),
            ("bait.html", f'<a rel="{DUP_REL}" href="#">x</a>'),
            ("bait.html", f"<p>{DUP} thing</p>"),
            ("bait.py", f'x = "{DUP}"'),
            ("bait.yml", f"key: {DUP}"),
            ("bait.json", f'{{ "a": "{DUP}" }}'),
        ):
            with self.subTest(file=name, line=line):
                self.assertEqual([], self.kinds(f"{line}\n", {"dupword"}, name=name))

    def test_two_comments_on_one_line_are_judged_separately(self) -> None:
        """Joining them would read the second comment's opening word as a repeat of the first's."""
        word = DUP.split()[0]
        pair = f"<!-- Ends with {word} --><!-- {word.capitalize()} opens -->\n"
        self.assertEqual([], self.kinds(pair, {"dupword"}, name="bait.html"))

    def test_inline_code_is_not_prose(self) -> None:
        """A backticked token is quoted, the same exemption every other prose rule takes."""
        self.assertEqual([], self.kinds(f"The `{DUP}` field.\n", {"dupword"}))
        self.assertEqual([], self.kinds(f"# The `{DUP}` field.\n", {"dupword"}, name="bait.py"))

    def test_the_repo_is_clean_of_duplicated_words(self) -> None:
        """The rule gates in CI, so the tree it gates has to pass it today and not eventually."""
        found = [
            f"{prose_lint.rel(p)}:{ln}"
            for p in prose_lint.discover(["."])
            for ln, kind, _ in prose_lint.check_file(p, {"dupword"})
            if kind == "dupword"
        ]
        self.assertEqual([], found)


class TestSpanPairingInWordRules(BaitCase):
    """The `dupword` and `spelling` rules read a code span paired as Markdown pairs it."""

    def test_text_after_a_wrapped_double_or_escaped_span_is_read(self) -> None:
        for rule, word in (("dupword", "word word"), ("spelling", "colour")):
            for opener in ("See `a\nb`", "See ``a ` b``", "See \\`"):
                text = f"{opener} {word} then `c`.\n"
                with self.subTest(rule=rule, text=text):
                    self.assertEqual([rule], self.kinds(text, {rule}))


class TestSpellingRule(BaitCase):
    """The `spelling` rule on Markdown prose and on comment units."""

    def messages(self, text: str, name: str = "bait.md") -> list[str]:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return [msg for _, _, msg in prose_lint.check_file(path, {"spelling"})]

    def test_every_banned_spelling_is_caught_and_its_us_form_is_not(self) -> None:
        """The live table drives the case, so a word added to it arrives already proven."""
        for british, us in prose_lint.BRITISH.items():
            with self.subTest(word=british):
                self.assertEqual(["spelling"], self.kinds(f"One {british} here.\n", {"spelling"}))
                self.assertEqual([], self.kinds(f"One {us} here.\n", {"spelling"}))

    def test_the_finding_names_the_replacement(self) -> None:
        word = "behavi" + "our"
        self.assertEqual(
            [f"British spelling '{word}' -> 'behavior'"], self.messages(f"The {word} of it.\n")
        )

    def test_a_match_keeps_the_case_the_source_wrote(self) -> None:
        """A capitalized or shouted word gets a replacement it can be swapped in for."""
        word = "colo" + "ur"
        for written, offered in ((word.capitalize(), "Color"), (word.upper(), "COLOR")):
            with self.subTest(written=written):
                self.assertEqual(
                    [f"British spelling '{written}' -> '{offered}'"],
                    self.messages(f"{written} of the box.\n"),
                )

    def test_a_word_that_is_also_correct_us_english_is_not_banned(self) -> None:
        """`analyses` is the plural of `analysis`, and `cancelled` is an Actions job status."""
        for word in ("analyses", "cancelled", "analysis", "advertise", "surprise", "exercise"):
            with self.subTest(word=word):
                self.assertEqual([], self.kinds(f"One {word} here.\n", {"spelling"}))

    def test_the_ing_form_is_caught_wherever_the_ed_form_is(self) -> None:
        for british, us in (
            ("catalo" + "guing", "cataloging"),
            ("cent" + "ring", "centering"),
            ("fib" + "ring", "fibering"),
            ("lit" + "ring", "litering"),
            ("met" + "ring", "metering"),
            ("theat" + "ring", "theatering"),
        ):
            with self.subTest(word=british):
                self.assertEqual(
                    [f"British spelling '{british}' -> '{us}'"], self.messages(f"A {british}.\n")
                )

    def test_a_banned_spelling_inside_a_word_is_not_a_match(self) -> None:
        """The pattern is word-anchored, so a longer word that contains one is left alone."""
        for word in ("parameter", "collaborate", "metering"):
            with self.subTest(word=word):
                self.assertEqual([], self.kinds(f"One {word} here.\n", {"spelling"}))

    def test_code_is_not_prose_outside_markdown(self) -> None:
        """A source file is read through its comments, so an identifier or a table is not bait.

        This is what keeps prose_lint.py from reporting its own lookup table.
        """
        word = "organis" + "ation"
        self.assertEqual([], self.kinds(f"x = '{word}'\n", {"spelling"}, name="bait.py"))
        self.assertEqual(
            ["spelling"], self.kinds(f"# The {word} of it.\n", {"spelling"}, name="bait.py")
        )

    def test_inline_code_is_not_prose(self) -> None:
        """A backticked word is a quoted token, the same exemption every other prose rule takes."""
        word = "licen" + "ce"
        self.assertEqual([], self.kinds(f"The `{word}` field.\n", {"spelling"}))
        self.assertEqual([], self.kinds(f"# The `{word}` field.\n", {"spelling"}, name="bait.py"))

    def test_the_repo_is_clean_of_british_spellings(self) -> None:
        """The rule gates in CI, so the tree it gates has to pass it today and not eventually."""
        found = [
            f"{prose_lint.rel(p)}:{ln}"
            for p in prose_lint.discover(["."])
            for ln, kind, _ in prose_lint.check_file(p, {"spelling"})
            if kind == "spelling"
        ]
        self.assertEqual([], found)


class TestCommentWrapRule(BaitCase):
    """The `comment-wrap` and `comment-case` rules, the one function reporting both."""

    COMMENT_RULES: ClassVar[set[str]] = {"comment-wrap", "comment-case", "comment-added"}

    def case_flag(self, name: str, text: str) -> list[str]:
        return self.kinds(text, {"comment-case"}, name=name)

    def wrap_flag(self, text: str) -> list[str]:
        return self.kinds(text, {"comment-wrap"}, name="tool.py")

    def test_a_heredoc_apostrophe_does_not_hide_a_later_run_comment(self) -> None:
        """The apostrophe opened a string running to the next quote, hiding the comment between."""
        text = (
            "- run: |\n"
            '    cat >> "$GITHUB_STEP_SUMMARY" <<EOF\n'
            "    The build didn't publish.\n"
            "    EOF\n"
            "    # retry the upload.\n"
            "    jq -r '.x' o.json\n"
        )
        self.assertEqual(["comment-case"], self.case_flag("x.yml", text))
        self.assertEqual([(5, "retry the upload.")], [c[:2] for c in self.comments("x.yml", text)])

    def test_a_comment_inside_a_heredoc_body_keeps_its_own_line(self) -> None:
        """The body is lexed alone, so a comment of an inline script in it is numbered correctly."""
        text = "- run: |\n    python <<EOF\n    x = 1  # note it.\n    EOF\n    # later one.\n"
        lines = [c[0] for c in self.comments("x.yml", text)]
        self.assertEqual([3, 5], lines)

    def test_a_shift_or_quoted_marker_is_no_heredoc_and_hides_no_comment(self) -> None:
        for body in ('r="$(\n      echo $((1<<bits))\n    )"', 'msg="cat <<EOF\n    then type"'):
            text = f"- run: |\n    {body}\n    # a later comment.\n"
            last = text.count("\n")
            self.assertEqual([last], [c[0] for c in self.comments("x.yml", text)], body)

    def test_a_wrapped_code_span_does_not_move_a_comment_line(self) -> None:
        text = "See `run\nit` and <!-- fix this. -->\nthen run it again.\n"
        self.assertEqual([2], [c[0] for c in self.comments("a.md", text)])

    def test_a_shift_in_a_multiline_quote_hides_no_comment(self) -> None:
        text = '- run: |\n    python3 -c "\n    mask = 1 << bits\n    "\n    # a later comment.\n'
        self.assertEqual([5], [c[0] for c in self.comments("x.yml", text)])

    def test_a_code_span_of_spaces_or_leading_the_comment_text_is_numbered(self) -> None:
        for text in (
            "Use (` `) <!-- fix this. -->\n",
            "Write `see <!-- check this. -->` here,\nthen <!-- check this. -->\n",
        ):
            self.assertEqual([text.count("\n")], [c[0] for c in self.comments("a.md", text)])

    def test_a_one_word_code_span_is_not_searched_twice(self) -> None:
        """A second search for the word found it inside the comment and pushed the column past it."""
        found = self.comments("a.md", "Run `fix` <!-- fix this. -->\n")
        self.assertEqual([(1, "fix this.", False)], found)

    def test_heredoc_bodies_come_from_shell_state_not_a_guess(self) -> None:
        """Each shape hid or showed the later comment on line 5 or 6 by a guess at what opens a body."""
        fixtures = {
            "r1": (
                "python3 -c '",
                "mask = 1 << bits",
                "'",
                "# a later comment.",
                "jq -r '.x' o.json",
            ),
            "s2": (
                "# A shift such as 1<<n is fine.",
                "cat <<EOF",
                "The build didn't publish.",
                "EOF",
                "# retry the upload.",
            ),
            "s3": (
                "python3 -c 'print(1<<n)'",
                "cat <<EOF",
                "The build didn't publish.",
                "EOF",
                "# retry the upload.",
            ),
            "p1": (
                'echo "a \\" b"',
                "cat <<EOF",
                "The build didn't publish.",
                "EOF",
                "# retry the upload.",
            ),
            "d": (
                'body="$(cat <<EOF',
                "The build didn't publish.",
                "EOF",
                ')"',
                "# retry the upload.",
            ),
            "hyphen": (
                "cat <<END-OF-TEXT",
                "The build didn't publish.",
                "END-OF-TEXT",
                "# retry the upload.",
            ),
            "indented": (
                "cat <<EOF",
                "  EOF",
                "The build didn't publish.",
                "EOF",
                "# retry the upload.",
            ),
        }
        for name, rows in fixtures.items():
            text = "- run: |\n" + "".join(f"    {r}\n" for r in rows)
            got = [
                (c[0], c[1])
                for c in self.comments("x.yml", text)
                if c[1].startswith(("retry", "a later"))
            ]
            line = 2 + next(i for i, r in enumerate(rows) if r.startswith(("# retry", "# a later")))
            self.assertEqual([line], [g[0] for g in got], name)

    def test_a_hyphenated_delimiter_ends_a_shell_file_heredoc(self) -> None:
        text = "#!/usr/bin/env bash\ncat <<END-OF-TEXT\nhi\nEND-OF-TEXT\n# retry the upload.\n"
        self.assertEqual([5], [c[0] for c in self.comments("h.sh", text)])

    def test_a_delimiter_opening_on_a_digit_ends_on_its_terminator(self) -> None:
        """The apostrophe in a `<<123` body opened a string hiding the comment after it."""
        rows = ("cat <<123", "The build didn't publish.", "123", "# retry the upload.", "jq '.x'")
        for name, text in (
            ("x.yml", "- run: |\n" + "".join(f"    {r}\n" for r in rows)),
            ("h.sh", "".join(f"{r}\n" for r in rows)),
        ):
            got = [c[:2] for c in self.comments(name, text)]
            self.assertEqual([(text.count("\n") - 1, "retry the upload.")], got, name)

    def test_a_shift_by_a_number_opens_no_heredoc(self) -> None:
        """Bash reads `<<2` as a shift in arithmetic, so a label opening on a digit needs its line."""
        for code in ("(( x << 2 ))", "a[1<<2]=v", "echo $[1<<2]", "let x=1<<2", "echo $((1<<2))"):
            with self.subTest(code=code):
                text = f"{code}\nThe build didn't publish.\n# After.\n"
                self.assertEqual([3], [c[0] for c in self.comments("a.sh", text)])

    def test_a_second_heredoc_on_one_opener_line_ends_on_its_own_terminator(self) -> None:
        rows = ("diff - /dev/fd/3 <<A 3<<'B'", "one", "A", "The build didn't publish.", "B")
        tail = ("# retry the upload.", "jq -r '.x' o.json")
        for name, text in (
            ("x.yml", "- run: |\n" + "".join(f"    {r}\n" for r in rows + tail)),
            ("h.sh", "".join(f"{r}\n" for r in rows + tail)),
        ):
            got = [c[:2] for c in self.comments(name, text)]
            self.assertEqual([(text.count("\n") - 1, "retry the upload.")], got, name)

    def test_each_of_two_heredoc_bodies_on_one_opener_is_lexed_alone(self) -> None:
        """An apostrophe in the first body ran a string through the second body's comment."""
        rows = (
            "python - /dev/fd/3 <<A 3<<'B'",
            "The build didn't publish.",
            "A",
            "x = 1  # note it.",
        )
        rest = ("print('done')", "B", "# After.")
        text = "- run: |\n" + "".join(f"    {r}\n" for r in (*rows, *rest))
        self.assertEqual(
            [(5, "note it."), (8, "After.")], [c[:2] for c in self.comments("x.yml", text)]
        )

    def test_a_second_opener_with_no_terminator_leaves_the_first_body_alone(self) -> None:
        text = "cat <<A <<<x y<<z\nbody\nA\n# After.\n"
        self.assertEqual([(4, "After.")], [c[:2] for c in self.comments("a.sh", text)])

    def test_a_quoted_or_commented_opener_queues_no_second_body(self) -> None:
        """A `<<EOF` after a quote or a `#` ran the body on to a later heredoc's `EOF`."""
        for opener in ("cat <<EOF | grep -c '<<EOF'", "cat <<EOF  # read up to the <<EOF line"):
            with self.subTest(opener=opener):
                text = f"{opener}\nx\nEOF\n# After.\ncat <<EOF\ny\nEOF\n"
                self.assertEqual([4], [c[0] for c in self.comments("a.sh", text)])

    def test_a_dash_second_opener_ends_on_its_tab_indented_terminator(self) -> None:
        text = "diff - /dev/fd/3 <<A 3<<-B\none\nA\nThe build didn't.\n\tB\n# After.\njq '.x'\n"
        self.assertEqual([6], [c[0] for c in self.comments("a.sh", text)])

    def test_a_non_shell_run_step_takes_no_heredoc_split(self) -> None:
        """A Python shift by a name read as an opener cut a triple-quoted string in two."""
        script = '    m = 1 << n; s = """\n    # not a comment\n    """\n    # real\n'
        for step in (
            "- shell: python\n  run: |\n" + script,
            "- name: x\n  run: |\n" + script + "  shell: python\n",
            "- shell: pwsh {0}\n  run: |\n" + script,
            "- shell: 'python'\n  run: |\n" + script,
            "- shell: /usr/bin/python3 {0}\n# name: old\n  run: |\n" + script,
        ):
            with self.subTest(step=step):
                got = [c[1] for c in self.comments("x.yml", step) if c[1] != "name: old"]
                self.assertEqual(["real"], got)
        for step in ("- shell: bash -e {0}\n  run: |\n", "- shell: python\n- run: |\n"):
            with self.subTest(step=step):
                got = [c[1] for c in self.comments("x.yml", step + script)]
                self.assertEqual(["not a comment"], got)

    def test_a_code_span_sharing_words_with_earlier_prose_does_not_move_the_comment(self) -> None:
        text = "I see this, `see <!-- check this. --> this`\n    <!-- check this. -->\n"
        self.assertEqual([2], [c[0] for c in self.comments("a.md", text)])

    def test_a_stray_backtick_does_not_hide_the_first_of_two_equal_comments(self) -> None:
        """An escaped, commented, or attribute backtick paired with a later one and blanked both."""
        for stray in ("\\`", "<!-- a ` -->", '<a title="`">', "<https://example.test/`>"):
            with self.subTest(stray=stray):
                text = f"Start {stray} and <!-- x --> one\nthen \\` and\nlater <!-- x --> two.\n"
                got = [c[0] for c in self.comments("a.md", text) if c[1] == "x"]
                self.assertEqual([1, 3], got)

    def test_a_less_than_sign_opens_no_tag_around_a_code_span(self) -> None:
        """A tag is what the Markdown parser reads as one, so the code span after `a<b` is blanked."""
        for text in (
            "Use a<b then `<!-- x -->` > c,\nthen <!-- x --> two.\n",
            'Use a<b "see `<!-- x -->`\nand" > c, then <!-- x --> two.\n',
            "Start <!--> a `<!-- x -->` b\nthen <!-- x --> two.\n",
        ):
            with self.subTest(text=text):
                got = [c[0] for c in self.comments("a.md", text) if c[1] == "x"]
                self.assertEqual([2], got)

    def test_an_inline_code_span_holding_a_comment_text_is_not_its_line(self) -> None:
        """The search for the comment stopped on the code span's line, one line too early."""
        text = "Write `<!-- check this later. -->` here,\nthen <!-- check this later. -->\n"
        self.assertEqual([(2, "check this later.")], [c[:2] for c in self.comments("a.md", text)])

    def test_a_run_on_is_caught_in_every_comment_syntax(self) -> None:
        """One case per syntax, so a failure names the language whose extractor broke."""
        for name, text in (
            ("a.cs", f"// {self.RUN_ON}\n"),
            ("a.cs", f"/* {self.RUN_ON} */\n"),
            ("a.cpp", f"// {self.RUN_ON}\n"),
            ("a.c", f"/* {self.RUN_ON} */\n"),
            ("a.py", f"x = 1  # {self.RUN_ON}\n"),
            ("a.sh", f"# {self.RUN_ON}\n"),
            ("a.ps1", f"<# {self.RUN_ON} #>\n"),
            ("a.yml", f"# {self.RUN_ON}\n"),
            ("a.toml", f"# {self.RUN_ON}\n"),
            ("a.ini", f"; {self.RUN_ON}\n"),
            ("a.jsonc", f"// {self.RUN_ON}\n"),
            ("a.json", f"// {self.RUN_ON}\n"),
            ("a.code-workspace", f"// {self.RUN_ON}\n"),
            ("a.xml", f"<!-- {self.RUN_ON} -->\n"),
            ("a.csproj", f"<!-- {self.RUN_ON} -->\n"),
        ):
            with self.subTest(file=name, syntax=text.strip()[:12]):
                self.assertEqual(["comment-wrap"], self.flag(name, text))

    def test_a_step_marker_is_not_a_sentence_terminator(self) -> None:
        """A numbered step opening a comment is a label on the sentence after it, not a sentence.

        Reading the marker's dot as a terminator made `# 1. Deploy the hook.` two sentences, so
        every numbered step in the fleet's scripts reported as a run-on. The marker is stripped
        before the sentence checks, which also lets comment-case see the real opening word.
        """
        for marker in ("1.", "2.", "10.", "1)", "3)"):
            with self.subTest(marker=marker):
                self.assertEqual([], self.flag("a.sh", f"# {marker} Deploy the hook.\n"))

    def test_a_step_marker_does_not_hide_a_real_run_on(self) -> None:
        """Stripping the marker must not stop the rule seeing what follows it."""
        self.assertEqual(["comment-wrap"], self.flag("a.sh", f"# 1. {self.RUN_ON}\n"))

    def test_an_ellipsis_is_not_a_sentence_terminator(self) -> None:
        """An ellipsis marks an elision inside one sentence, so its closing dot does not end one.

        Reading it as a terminator made a schematic comment two sentences. The split the rule then
        asked for would have broken the fragment the line exists to show.
        """
        self.assertEqual([], self.flag("a.py", "# .editorconfig: [glob] ... end_of_line = lf\n"))

    def test_an_ellipsis_does_not_hide_a_real_run_on(self) -> None:
        """The guard is one dot wide, so a terminator later on the line is still caught."""
        self.assertEqual(
            ["comment-wrap"],
            self.flag("a.py", "# Take the first ... and the rest. Another sentence.\n"),
        )

    def test_an_ellipsis_before_a_question_or_bang_still_terminates(self) -> None:
        """The guard covers the dot alternative only, since `?` and `!` after an ellipsis do end a sentence.

        Guarding the whole terminator class would have read these as one sentence. That is because
        the `?` and the `!` are each preceded by the ellipsis' closing dot.
        """
        for terminator in ("?", "!"):
            with self.subTest(terminator=terminator):
                self.assertEqual(
                    ["comment-wrap"], self.flag("a.py", f"# Really...{terminator} Yes it does.\n")
                )

    def test_a_step_marker_does_not_hide_a_lowercase_opening(self) -> None:
        """Before the strip, the digit read as the opening character, so comment-case never fired."""
        self.assertEqual(["comment-case"], self.flag("a.sh", "# 1. deploy the hook.\n"))

    def test_a_decimal_is_not_a_step_marker(self) -> None:
        """The marker pattern requires trailing whitespace, so a version or decimal is untouched."""
        self.assertEqual([], self.flag("a.sh", "# 3.13 is the pinned interpreter.\n"))

    def test_a_marker_inside_a_string_is_not_a_comment(self) -> None:
        for name, text in (
            ("a.cs", 'var s = "// no. Really.";\n'),
            ("a.sh", 'echo "# no. Really."\n'),
            ("a.json", '{"url": "https://x/y. Z"}\n'),
            ("a.py", 'u = "http://x/#f. G"\n'),
        ):
            with self.subTest(file=name):
                self.assertEqual([], self.flag(name, text))

    def test_a_comment_that_is_only_a_uri_is_a_reference_not_a_sentence(self) -> None:
        """It cannot be capitalized or restructured without corrupting the address it carries.

        A reference block opening a config file is the ordinary shape. So before this exemption
        every repo carrying one inherited a finding no edit could answer.
        """
        for name, text in (
            ("a.yml", "# https://docs.github.com/en/code-security/dependabot\n"),
            (".editorconfig", "; https://editorconfig.org\n"),
            ("a.cs", "// http://example.com/a_b.c\n"),
            ("a.xml", "<!-- https://example.com/schema -->\n"),
            ("a.yml", "# <https://example.com/bracketed>\n"),
            ("a.sh", "# ftp://example.com/pub\n"),
        ):
            with self.subTest(file=name, comment=text.strip()):
                self.assertEqual([], self.flag(name, text))

    def test_a_uri_block_does_not_make_the_next_line_a_continuation(self) -> None:
        """Consecutive reference lines are separate addresses, not one sentence wrapping."""
        self.assertEqual(
            [], self.flag("a.yml", "# https://example.com/one\n# https://example.com/two\n")
        )

    def test_the_scheme_is_case_insensitive(self) -> None:
        """RFC 3986 makes the scheme case-insensitive, so an uppercase one is the same reference.

        The continuation case is the one that matters. That is because a scheme the exemption misses
        puts the reference line back in the wrap logic. That is the false positive this exemption
        removes.
        """
        self.assertEqual(
            [], self.flag("a.yml", "# HTTPS://example.com/one\n# Describes the format.\n")
        )
        self.assertEqual([], self.flag("a.yml", "# Https://example.com/one\n"))

    def test_an_unbalanced_angle_bracket_is_not_a_delimited_uri(self) -> None:
        """One bracket is a typo rather than a delimiter, so it is reported instead of exempted."""
        for body in ("<https://example.com/one", "https://example.com/one>"):
            with self.subTest(body=body):
                self.assertFalse(prose_lint.BARE_URI.match(body))
        self.assertTrue(prose_lint.BARE_URI.match("<https://example.com/one>"))

    def test_a_uri_inside_a_sentence_is_still_prose(self) -> None:
        """The whole body has to be the address, or the exemption would swallow real prose."""
        self.assertEqual(
            ["comment-wrap"], self.flag("a.yml", f"# See https://example.com. {self.RUN_ON}\n")
        )
        self.assertEqual(
            ["comment-case"], self.flag("a.yml", "# see https://example.com for the options\n")
        )

    def test_a_documentation_comment_is_left_to_codestyle(self) -> None:
        """An XML doc comment and a docstring may run to paragraphs, which CODESTYLE governs."""
        self.assertEqual([], self.flag("a.cs", f"/// <summary>{self.RUN_ON}</summary>\n"))
        self.assertEqual([], self.flag("a.py", f'"""{self.RUN_ON}"""\n'))

    def test_a_wrapped_sentence_is_caught_and_adjacency_is_required(self) -> None:
        """Two comments with code between them are separate, not one wrapped sentence."""
        self.assertEqual(
            ["comment-wrap"],
            self.flag("a.py", "# A sentence that keeps\n# going onto the next line.\n"),
        )
        self.assertEqual([], self.flag("a.py", "# A label here\nx = 1\n# Another label\n"))

    def test_machinery_and_abbreviations_are_not_prose(self) -> None:
        for text in (
            "#!/usr/bin/env python3\n",
            "# ------------\n",
            "# noqa: S603 - fixed argv\n",
            "# Uses e.g. Docker and i.e. Podman here.\n",
            "# Bump to 3.13 for the runner.\n",
            "# See audit.py and validate.py for this.\n",
        ):
            with self.subTest(text=text.strip()[:30]):
                self.assertEqual([], self.flag("a.py", text))

    def test_a_sentence_opening_in_lowercase_is_flagged(self) -> None:
        """A lowercase opening reads as the continuation of the line above it."""
        self.assertEqual(["comment-case"], self.flag("a.py", "# details are allowed here.\n"))

    def test_a_genuine_continuation_is_not_a_case_error(self) -> None:
        """A wrapped sentence is one finding, not two: the lowercase start is expected there."""
        self.assertEqual(
            ["comment-wrap"],
            self.flag("a.py", "# A sentence that keeps\n# going onto the next line.\n"),
        )

    def test_a_commented_out_key_is_not_a_sentence(self) -> None:
        """`# ignore:` heading a disabled block is configuration, and capitalizing it breaks the key.

        The rule pointed at a codecov snippet whose commented-out `ignore:` block a repo uncomments.
        So following the finding would have corrupted the file the exemption exists to protect.
        """
        for text in ('# ignore:\n#   - "Sandbox/**"\n', "# Outputs:\n"):
            with self.subTest(text=text.splitlines()[0]):
                self.assertEqual([], self.flag("a.yml", text))

    def test_a_key_and_its_value_are_configuration_rather_than_a_sentence(self) -> None:
        """`comment-case` reads the first character, so a key opening lowercase could not pass.

        The reported case is the `External usage:` header a fleet of ESPHome templates carries.
        `# packages:` was already exempt as a lone key and the line under it was not. What passed is
        any key opening on something other than a lowercase letter, and each such spelling changes
        what a reader pastes. A capitalized, quoted or underscored key changes the key. A leading
        dash is a different YAML construct from the mapping it belongs to. The same snippet already
        passes inside a Markdown fence.
        """
        header = (
            "# External usage:\n"
            "# packages:\n"
            "#   device: github://ptr727/ESPHome-Config/templates/x.yaml@main\n"
        )
        self.assertEqual([], self.flag("a.yml", header))
        # Two snippet lines running together are two snippet lines, not a wrapped sentence.
        self.assertEqual([], self.flag("b.yml", "# Wiring:\n#   sda: GPIO17\n#   scl: GPIO16\n"))

    def test_a_value_carrying_a_space_is_still_judged(self) -> None:
        """The shape is one key and one value, which is what keeps prose inside the rule."""
        self.assertEqual(["comment-case"], self.flag("a.yml", "# note: this value has spaces\n"))

    def test_the_shape_needs_the_space_after_its_colon(self) -> None:
        """The space is the shape rather than decoration, a key and a value being two tokens.

        An empty key is not asserted here. That is because a body opening on its colon opens on no
        lowercase letter. So `comment-case` never reads it, and widening the key would pin nothing.
        """
        self.assertEqual(["comment-case"], self.flag("a.yml", "# key:value\n"))

    def test_a_two_token_body_punctuated_as_a_sentence_is_still_judged(self) -> None:
        """Without the guard the shape exempts any two-word sentence.

        It silenced a real wrapped sentence whose continuation happened to be two tokens.
        `is_tool_directive` pairs a guard with its own anchor the same way, for the same failure.
        The guard does cost: a value ending in a full stop is refused, `origin: example.com.`
        being the case. Dropping the full stop from `SNIPPET_END` would re-exempt the wrapped
        sentence the guard exists for, so it stays.
        """
        for body in ("# one: two.\n", "# conclusion: wrong!\n", "# result: unchanged.\n"):
            with self.subTest(body=body.strip()):
                self.assertEqual(["comment-case"], self.flag("a.yml", body))
        self.assertEqual(
            ["comment-wrap"],
            self.flag("b.yml", "# The rule reads the file at\n# hand: correctly.\n"),
        )

    def test_a_punctuated_markdown_html_comment_is_still_prose(self) -> None:
        """That branch keeps a punctuated HTML comment deliberately, and this must not take it."""
        self.assertEqual(
            ["comment-case"], self.flag("a.md", "Text.\n\n<!-- result: unchanged. -->\n")
        )

    def test_a_sentence_wrapping_through_a_snippet_line_loses_its_wrap(self) -> None:
        """One of the exemption's costs, pinned so a later change meets it rather than finds it.

        A two-token body carrying no terminator is exempt wherever it sits. A sentence wrapping
        through one loses the wrap, and the line under it is reported for case instead. A sentence
        ending on one loses the wrap with no finding at all, which is the quieter half. The sentence
        guard cannot reach either, the body ending in no punctuation.
        """
        self.assertEqual([], self.flag("c.yml", "# The value the hook reads is\n# empty: false\n"))
        self.assertEqual(
            ["comment-case"],
            self.flag("a.yml", "# The value the hook reads is\n# empty: false\n# by default.\n"),
        )

    def test_a_configuration_run_is_exempt_in_the_widened_shape(self) -> None:
        """The four shapes the single-token value could not reach, each as a two-line run.

        A YAML tag value, a quoted value carrying a space, and a key-value line with a trailing
        comment each split on a space. So the narrow shape read every one of them as prose and asked
        the author to capitalize a key a reader pastes. The fourth is the separator rather than the
        value: `=` spells the same shape that `:` does, and the narrow one read neither.
        """
        for label, text in (
            ("tag", "#   board: !include board.yaml\n#   label: friendly\n"),
            ("quoted", '# label: "Compressor 1"\n# other: "Compressor 2"\n'),
            ("trailing", "# sda: GPIO15 # a strapping pin\n# scl: GPIO16 # another one\n"),
            ("equals", '# requires-python = ">=3.9"\n# dependencies = ["bleak"]\n'),
        ):
            with self.subTest(shape=label):
                self.assertEqual([], self.flag("a.yml", text))

    def test_a_metadata_block_is_skipped_whole_whatever_it_declares(self) -> None:
        """One key is not a run, and `uv` parses the block verbatim, so no reformatting is available.

        The language data declares the block's form, so the rules skip it whole rather than by run.
        """
        table = (
            '# /// script\n# dependencies = [\n#   "bleak",\n# ]\n#\n# [tool.uv]\n'
            '# exclude-newer = "2026-01-01T00:00:00Z"\n# ///\nx = 1\n'
        )
        for label, block in (
            ("one key", '# /// script\n# requires-python = ">=3.9"\n# ///\nx = 1\n'),
            ("two keys", '# /// script\n# requires-python = ">=3.9"\n# dependencies = []\n# ///\n'),
            ("tool table", table),
        ):
            with self.subTest(case=label):
                self.assertEqual([], self.flag("a.py", block))

    def test_a_sentence_wrapping_into_a_run_loses_its_wrap(self) -> None:
        """The third cost, pinned so a later change meets it rather than finds it.

        The narrow shape already carries this one, and the wider shape makes it reachable from any
        unterminated key-and-rest-of-line body. A sentence wrapping into a run loses its wrap with
        nothing reported. One wrapping out of a run has the line under it reported for case.
        """
        into = '# The hook reads the value from\n# label: "Compressor 1"\n# other: "Compressor 2"\n'
        self.assertEqual([], self.flag("a.yml", into))
        out = (
            "# The hook reads\n"
            "# note: the first value\n"
            "# note: the second value\n"
            "# and then stops.\n"
        )
        self.assertEqual(["comment-case"], self.flag("b.yml", out))

    def test_one_configuration_line_alone_still_reports(self) -> None:
        """The exemption's accepted cost, pinned so a later change meets it rather than finds it.

        Widening the anchor hands it to a marker comment, `note: obsolete` carrying exactly the
        shape of a configuration line. Two is what separates a block from a marker, so a genuine
        one-line snippet in the widened shape is read as prose.
        """
        self.assertEqual(["comment-case"], self.flag("a.yml", '# label: "Compressor 1"\nx: 1\n'))

    def test_prose_above_a_usage_block_is_still_read(self) -> None:
        """Why the run is the configuration lines rather than the comment block holding them.

        A wrapper script opens on sentences and closes on invocation lines, all in one comment
        block. Exempting the block would stop both rules reading the sentences above it.
        """
        text = (
            "# The wrapper runs the installer with a\n"
            "# python of any supported version.\n"
            "#   Run: scripts/install.sh\n"
            "#   Or: AGENTS_HOME=/x scripts/install.sh\n"
            "x=1\n"
        )
        self.assertEqual(["comment-wrap"], self.flag("a.sh", text))

    def test_a_body_closing_as_a_sentence_is_not_a_configuration_line(self) -> None:
        """The guard the narrow shape already pairs with its anchor, applied to the wider one.

        Both bodies open on a word and a colon, so the anchor alone reads them as a two-line
        configuration block and exempts the pair. Each closes as a sentence does, which is what
        the guard reads, so both are judged as the prose they are and both report.
        """
        text = "# note: the value is read once.\n# todo: the value is read twice.\n"
        self.assertEqual(["comment-case", "comment-case"], self.flag("a.yml", text))

    def test_the_exemption_holds_in_every_comment_syntax(self) -> None:
        """One case per syntax, so a failure names the language whose extractor broke.

        Seven file names covering six specs proved nothing about the markers they never used. These
        eleven reach ten of the eleven syntaxes the table declares. The kicad spec is the one
        neither this case nor the run-on case beside it reaches.
        """
        snippet = "sda: GPIO17"
        for name, text in (
            ("a.cs", f"// Wiring:\n//   {snippet}\n"),
            ("a.c", f"/* Wiring: */\n/*   {snippet} */\n"),
            ("a.py", f"# Wiring:\n#   {snippet}\n"),
            ("a.sh", f"# Wiring:\n#   {snippet}\n"),
            ("a.ps1", f"<# Wiring: #>\n<#   {snippet} #>\n"),
            ("a.yml", f"# Wiring:\n#   {snippet}\n"),
            ("a.toml", f"# Wiring:\n#   {snippet}\n"),
            ("a.ini", f"; Wiring:\n;   {snippet}\n"),
            ("a.jsonc", f"// Wiring:\n//   {snippet}\n"),
            ("a.xml", f"<!-- Wiring: -->\n<!--   {snippet} -->\n"),
            ("a.css", f"/* Wiring: */\n/*   {snippet} */\n"),
        ):
            with self.subTest(file=name, syntax=text.strip()[:12]):
                self.assertEqual([], self.flag(name, text))

    def test_a_value_ending_in_a_colon_is_still_configuration(self) -> None:
        """A colon ends configuration rather than a sentence, which is why `KEY_ONLY` exists.

        Guarded with `SENT_END`, whose set carries the colon, an address, an image tag and a drive
        letter were each refused. Each was told to capitalize its key, which is the finding this
        exemption exists to remove.
        """
        for value in ("fd00::", "ghcr.io/o/n:", "C:"):
            with self.subTest(value=value):
                self.assertEqual([], self.flag("a.yml", f"# Paths:\n#   root: {value}\n"))

    def test_a_marker_comment_is_exempt_which_is_the_common_cost(self) -> None:
        """The shape cannot tell a two-token marker from a two-token config line.

        This is the cost the rule pays most often, pinned so a later change meets it rather than
        discovers it. Narrowing it needs a reading of the value, which is a rule of its own.
        """
        for body in ("# todo: refactor\n", "# note: obsolete\n", "# fixme: later\n"):
            with self.subTest(body=body.strip()):
                self.assertEqual([], self.flag("a.yml", body))

    def test_a_colon_ending_real_prose_is_still_judged(self) -> None:
        """The exemption is one token wide, since prose closing on a colon has words before it."""
        self.assertEqual(["comment-case"], self.flag("a.yml", "# the outputs are these:\n"))

    def test_a_label_opening_a_definition_keeps_its_name(self) -> None:
        """`publish` names the output being documented, so capitalizing it renames what ships."""
        for text in (
            "#   publish - 'true' when this run should publish.\n",
            "#   stable  - 'true' when the target branch is main.\n",
            "# payload-file - create-or-update the ruleset by name.\n",
        ):
            with self.subTest(text=text.strip()[:30]):
                self.assertEqual([], self.flag("a.yml", text))

    def test_a_continuation_dash_is_not_read_as_a_label(self) -> None:
        """A wrapped line whose first word takes a spaced dash is a parenthetical, not a definition.

        Two live instances in the tree have this shape, and exempting them would have hidden the
        very construction the dash rule exists to catch. The label test is scoped to a line that
        opens a definition, so a continuation never reaches it.
        """
        self.assertEqual(
            ["comment-wrap"],
            self.flag(
                "a.yml",
                "# It needs every other\n# build - a target disabled on a smoke PR - does not.\n",
            ),
        )

    def test_a_label_does_not_hide_a_run_on(self) -> None:
        """The exemption answers the opening word only, so the sentence checks still see the prose."""
        self.assertEqual(["comment-wrap"], self.flag("a.yml", f"# publish - {self.RUN_ON}\n"))

    def test_a_capitalized_opening_and_a_code_token_are_both_accepted(self) -> None:
        """A backticked identifier does not open in lowercase, so it needs no restructuring."""
        for text in ("# The details element is allowed.\n", "# `ruff format` runs first.\n"):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.flag("a.py", text))

    def test_a_sentence_ending_in_an_acronym_is_still_two_sentences(self) -> None:
        """The initial guard anchored on any capital, and this codebase ends sentences in acronyms."""
        for text in (
            "# The check runs in CI. Another thing happens.\n",
            "# Pinned by SHA. Dependabot still bumps it.\n",
        ):
            with self.subTest(text=text.strip()[:40]):
                self.assertEqual(["comment-wrap"], self.flag("a.py", text))

    def test_a_second_sentence_may_open_in_either_case(self) -> None:
        """A lowercase opening is still a second sentence on the line."""
        self.assertEqual(
            ["comment-wrap"], self.flag("a.py", "# One thing happens. another thing happens.\n")
        )

    def test_an_initial_is_one_name_rather_than_two_sentences(self) -> None:
        """`J. Smith` is the case the guard exists for, and it must survive the widening."""
        self.assertEqual([], self.flag("a.py", "# Reviewed by J. Smith today.\n"))

    def test_a_trailing_comment_can_start_a_wrapped_sentence(self) -> None:
        """Clearing the predecessor on a trailing comment reported the wrong rule, not merely fewer.

        The pair below is a wrapped sentence. It was reported as a capitalization error, whose
        advice would have been to capitalize the continuation rather than to un-wrap it.
        """
        self.assertEqual(
            ["comment-wrap"],
            self.flag("a.py", "x = 1  # a sentence that keeps\n# going onto the next line.\n"),
        )

    def test_a_trailing_annotation_does_not_continue_the_line_above(self) -> None:
        """A trailing comment annotates its own line, so it cannot be a continuation."""
        self.assertEqual([], self.flag("a.py", "x = 1  # a thing that\ny = 2  # continues\n"))
        self.assertEqual(
            [], self.flag("a.py", "x = 1  # count of items\n# Another thing entirely.\n")
        )

    def test_a_comment_inside_a_fenced_block_is_skipped(self) -> None:
        """A fenced example is quoted code, so its comments belong to whatever is being shown."""
        self.assertEqual(
            [], self.flag("a.md", "Prose.\n\n```html\n<!-- One thing. Another thing. -->\n```\n")
        )
        self.assertEqual(
            ["comment-wrap"], self.flag("a.md", "Prose.\n\n<!-- One thing. Another thing. -->\n")
        )

    def test_an_unpunctuated_markdown_marker_is_a_label_not_a_sentence(self) -> None:
        """A tool matches these verbatim, so a capital or a split would break what reads them.

        The reference-link group headers, the ToC-omit directive, and the `agent-safety` install
        markers all open lowercase or sit adjacent. That reads as a sentence that failed to start or
        as one wrapping into the next.
        """
        for marker in (
            "<!-- omit from toc -->",
            "<!-- agent-safety v1 start -->",
            "<!-- Shields -->",
        ):
            with self.subTest(marker=marker):
                self.assertEqual([], self.flag("a.md", f"Prose.\n\n{marker}\n"))
        # Adjacent markers must not read as one sentence wrapping into the next.
        self.assertEqual(
            [], self.flag("a.md", "Prose.\n\n<!-- Shields -->\n<!-- agent-safety v1 start -->\n")
        )
        # A punctuated HTML comment is commentary, so it stays judged as prose.
        self.assertEqual(
            ["comment-wrap"], self.flag("a.md", "Prose.\n\n<!-- One thing. Another thing. -->\n")
        )
        # Outside Markdown the carve-out does not apply, since there the marker case does not arise.
        self.assertEqual(["comment-case"], self.flag("a.py", "# lowercase opening\n"))

    def test_a_block_opener_inside_a_line_comment_is_text(self) -> None:
        """Read as a real opener it opens a block, and the code lines below are linted as prose.

        The documentation form is the same case. Exempting it from linting must not leave the
        ceiling unbounded. Otherwise the syntax whose doc marker is a line comment reopens the
        defect.
        """
        for name, text in (
            ("a.cs", "// Match a /* opener here\nvar x = 1; // Two things. Here.\n"),
            ("a.cs", "/// See a /* opener here\nvar x = 1; // Two things. Here.\n"),
            ("a.ps1", "# Match a <# opener here\n$x = 1 # Two things. Here.\n"),
        ):
            with self.subTest(file=name, line=text.split("\n")[0]):
                self.assertEqual(["comment-wrap"], self.flag(name, text))

    def test_a_version_pin_is_machinery_rather_than_prose(self) -> None:
        """The action-pinning rule requires a trailing release-tag comment such as `# vX.Y.Z`, which is a label, not a sentence."""
        self.assertEqual([], self.flag("a.yml", "  uses: x@sha # v7.0.0\n"))
        self.assertEqual([], self.flag("a.yml", "  uses: x@sha # v3\n"))

    def test_a_sentence_naming_a_tool_is_judged_as_prose(self) -> None:
        for text, expected in (
            ("# The parser cannot read what prettier writes here.\n", ["comment-added"]),
            ("# The header below states the Copyright the vendor requires.\n", ["comment-added"]),
            (
                "# two sentences here. Here is another one about eslint.\n",
                ["comment-wrap", "comment-case", "comment-added"],
            ),
            ("# The noqa marker here is read per line.\n", ["comment-added"]),
            ("# Each type: ignore here names its code.\n", ["comment-added"]),
            ("# Bump to v2.3\n", ["comment-added"]),
            # A name has to end where the directive's word does, so a longer word opening prose is prose.
            (
                "# noqable starts here. Another sentence.\n",
                ["comment-wrap", "comment-case", "comment-added"],
            ),
            ("# eslintrc is read from the root.\n", ["comment-case", "comment-added"]),
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(expected, self.kinds(text, self.COMMENT_RULES, name="tool.py"))

    def test_a_directive_opening_the_body_is_still_exempt(self) -> None:
        for name, text in (
            ("tool.py", "# Copyright 2024 Example Corp.\n"),
            ("tool.py", "# SPDX-License-Identifier: MIT\n"),
            ("tool.py", "# pylint: disable=too-many-branches\n"),
            ("tool.py", "# noqa: S603 - fixed argv\n"),
            ("tool.py", "# type: ignore[import-untyped]\n"),
            ("run.sh", "# shellcheck disable=SC2086\n"),
            ("run.sh", "# shellcheck disable=SC1091  # A host file, not present at lint time.\n"),
            ("app.ts", "// eslint-disable-next-line no-console -- Logging is intended here.\n"),
            ("tool.py", "# ruff: noqa: E501 - the URLs cannot wrap.\n"),
            ("tool.py", "# flake8: noqa\n"),
            ("tool.py", "# flake8: noqa: E501\n"),
            ("tool.py", "# flake8=noqa\n"),
            ("tool.py", "# Flake8: noqa\n"),
            ("tool.py", "# v2.3\n"),
            ("app.ts", "// eslint-disable-next-line no-console\n"),
            ("app.ts", "// prettier-ignore\n"),
            ("settings.jsonc", "// cSpell:ignore exampleword\n"),
            ("Parse.cs", "// lang=json\n"),
            ("Parse.cs", "// language=regex\n"),
            ("Parse.cs", "// lang = json\n"),
        ):
            with self.subTest(name=name, text=text.strip()):
                self.assertEqual([], self.kinds(text, self.COMMENT_RULES, name=name))

    def test_a_directive_is_read_in_any_letter_case_its_tool_reads(self) -> None:
        """flake8, pycodestyle, and CSpell each read their own directive in any letter case."""
        for name, text in (
            ("tool.py", "# NOQA: E501\n"),
            ("tool.py", "# NoQA\n"),
            ("tool.py", "# NOPEP8\n"),
            ("tool.py", "# NoPep8: E501\n"),
            ("tool.py", "# NOPEP8: E501. Another sentence follows.\n"),
            ("tool.py", "# nopep8\n"),
            ("app.ts", "// cspell:ignore vendorid\n"),
            ("app.ts", "// CSPELL: ignore vendorid\n"),
            ("app.ts", "// spell-checker: disable\n"),
            ("app.ts", "// Spell-Checker:ignore vendorid\n"),
            ("app.ts", "// spellchecker:words vendorid\n"),
            ("app.ts", "// spell:ignore vendorid\n"),
            ("app.ts", "// Spell: disable\n"),
        ):
            with self.subTest(name=name, text=text.strip()):
                self.assertEqual([], self.kinds(text, self.COMMENT_RULES, name=name))

    def test_a_cspell_name_without_its_colon_is_prose(self) -> None:
        """CSpell reads its directive only with the colon, so a sentence opening on its name is judged."""
        for name, text in (
            ("app.ts", "// cspell reads the word list from the root.\n"),
            ("app.ts", "// spellchecker settings live in the root.\n"),
            ("app.ts", "// spell checking reads the word list from the root.\n"),
        ):
            with self.subTest(name=name, text=text.strip()):
                self.assertEqual(
                    ["comment-case", "comment-added"],
                    self.kinds(text, self.COMMENT_RULES, name=name),
                )

    def test_a_lowercase_directive_draws_no_case_finding(self) -> None:
        for text in (
            "# nosec B404\n",
            "# hadolint ignore=DL3008\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.case_flag("tool.py", text))

    def test_a_punctuated_sentence_opening_on_a_directive_name_is_still_judged(self) -> None:
        self.assertEqual(
            ["comment-case"], self.case_flag("tool.py", "# nosec the value is read once.\n")
        )

    def test_an_ordinary_lowercase_comment_still_draws_the_finding(self) -> None:
        self.assertEqual(
            ["comment-case"], self.case_flag("tool.py", "# details are allowed here.\n")
        )

    def test_the_line_after_a_directive_is_not_its_continuation(self) -> None:
        self.assertEqual(
            [], self.wrap_flag("# nosec B404\n# the next call is checked below.\nx = 1\n")
        )

    def test_a_lowercase_line_after_a_directive_is_judged_for_case_instead(self) -> None:
        self.assertEqual(
            ["comment-case"],
            self.kinds(
                "# nosec B404\n# the next call is checked below.\nx = 1\n",
                {"comment-wrap", "comment-case"},
                name="tool.py",
            ),
        )

    def test_a_trailing_directive_is_not_a_continuation_either(self) -> None:
        self.assertEqual(
            [],
            self.wrap_flag("import os  # nosec B404\n# the call is checked below.\n"),
        )

    def test_a_directive_followed_by_a_directive_draws_nothing(self) -> None:
        self.assertEqual([], self.wrap_flag("# nosec B404\n# hadolint ignore=DL3008\nx = 1\n"))

    def test_a_two_line_wrap_with_no_directive_is_still_reported(self) -> None:
        self.assertEqual(
            ["comment-wrap"], self.wrap_flag("# the next call is\n# checked below.\nx = 1\n")
        )

    def test_a_sentence_wrapping_into_a_directive_is_still_reported(self) -> None:
        self.assertEqual(["comment-wrap"], self.wrap_flag("# the value is\n# nosec B404\nx = 1\n"))


class TestCommentAddedRule(BaitCase):
    """The `comment-added` rule and the label and variable that stand it down."""

    PROSE = "# The value is read once, since the second read can disagree with the first.\n"
    # A `#` line inside a triple-quoted string, which is string text however the file parses.
    # The marker opens its line, so the `leading` filter cannot be what drops it.
    DOCSTRING = 'def f():\n    """Sharp usage:\n\n# to the parser and it stops.\n    """\n'

    def _write(self, text: str, name: str) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def stand_down_setup(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.bait = self.tmp / "tool.py"
        self.bait.write_text("# A comment line nobody asked for.\n", encoding="utf-8")

    def label_setup(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "tool.py").write_text("value = 1\n", encoding="utf-8")
        self.label_git("add", "-A")
        self.label_git("commit", "-qm", "base")
        (self.root / "tool.py").write_text(
            "# The value is read once, since the second read can disagree.\nvalue = 1\n",
            encoding="utf-8",
        )

    def label_git(self, *args: str) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.email=gate@example.invalid",
                "-c",
                "user.name=gate test",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    def test_a_comment_line_in_code_is_reported(self) -> None:
        self.assertEqual(
            ["comment-added"], self.kinds(self.PROSE, {"comment-added"}, name="tool.py")
        )

    def test_only_a_comment_that_opens_its_line_is_read(self) -> None:
        """A trailing comment is out of scope, and the languages below are why.

        Which mid-line marker opens a comment is a parser fact that differs by language. TOML and
        HCL carry a `#` inside a multi-line string, and a git pattern file holds no trailing comment
        at all. PowerShell opens one after almost anything, and shell after its metacharacters. Six
        attempts at deciding it from the marker's neighbourhood each got a language wrong. Each
        wrong answer either reported a line holding no comment or silenced one that held several. A
        marker opening its line is unambiguous in every language.
        """
        for text, name in (
            ("value = read()  # The second read can disagree.\n", "tool.py"),
            ("while [[ $# -gt 0 ]]; do\n", "t.sh"),
            ("- name: Check C# formatting step\n", "t.yml"),
            ("note: See (#1234) for the discussion of this change.\n", "a.yml"),
            ('description = """\nReference owner/repo#1234 when it lands.\n"""\n', "a.toml"),
            ("build/ # The output tree is ignored.\n", ".gitignore"),
            ("run_gate;# The gate is run once here.\n", "t.sh"),
        ):
            with self.subTest(name=name, text=text.strip().splitlines()[0]):
                self.assertEqual([], self.kinds(text, {"comment-added"}, name=name))

    def test_a_comment_opening_its_line_is_read_in_every_syntax(self) -> None:
        """The other half, so the narrowing cannot pass by reporting nothing at all."""
        for text, name in (
            ("# The store is read once here.\n", "t.sh"),
            ("# The store is read once here.\n", "t.yml"),
            ("// The store is read once here.\nlet x = 1;\n", "a.ts"),
            ("/* The store is read once here. */\n", "a.css"),
            ("<!-- The store is read once here. -->\n", "a.xml"),
            ("; The store is read once here.\n", "x.ini"),
            ("# The store is read once here.\n", "a.ps1"),
        ):
            with self.subTest(name=name):
                self.assertEqual(["comment-added"], self.kinds(text, {"comment-added"}, name=name))

    def test_a_line_closing_a_comment_before_code_is_not_reported(self) -> None:
        """Deleting it deletes the code after the closer and leaves the comment unterminated.

        A later comment on that line is not code, and a comment on a line of its own is still reported.
        """
        for name, code, opener, closer in (
            ("a.css", "a { color: red; }", "/*", "*/"),
            ("a.ts", "const y = 2;", "/*", "*/"),
            ("a.cs", "int y = 2;", "/*", "*/"),
            ("a.jsonc", '"b": 2', "/*", "*/"),
            ("a.html", "<p>y</p>", "<!--", "-->"),
            ("a.xml", "<b/>", "<!--", "-->"),
            ("a.csproj", "<b/>", "<!--", "-->"),
        ):
            with self.subTest(name=name):
                text = (
                    f"{code} {opener} A comment here.\nThe rest of it. {closer} {code}\n"
                    f"{opener} A real comment. {closer}\n"
                    f"{opener} A later one. {closer} {opener} And one more. {closer}\n"
                    f"{opener} A closer then code. {closer} {code}\n"
                    f"{opener} A. {closer} {opener} B. {closer} {code}\n"
                )
                path = self._write(text, name)
                found = prose_lint.check_file(path, {"comment-added"})
                self.assertEqual([3, 4], [n for n, _, _ in found])

    def test_config_carries_the_rule_as_code_does(self) -> None:
        for name, text in (
            (
                "workflow.yml",
                "# The base is the pull request's own, not the branch tip.\njobs: {}\n",
            ),
            ("settings.json", "// The base is the pull request's own, not the branch tip.\n{}\n"),
            ("deploy.sh", "# The base is the pull request's own, not the branch tip.\n"),
        ):
            with self.subTest(name=name):
                self.assertEqual(["comment-added"], self.kinds(text, {"comment-added"}, name=name))

    def test_an_instruction_to_a_tool_is_not_prose(self) -> None:
        """Deleting one of these changes what the file does, which is not what the rule asks for."""
        for line in (
            "#!/usr/bin/env python3\n",
            "value = read()  # noqa: E501\n",
            "value = read()  # type: ignore[arg-type]\n",
            "# ruff: noqa\n",
            "# shellcheck disable=SC2086\n",
        ):
            with self.subTest(line=line.strip()):
                self.assertEqual([], self.kinds(line, {"comment-added"}, name="tool.py"))

    def test_a_directive_name_opening_a_sentence_is_still_prose(self) -> None:
        """Anchoring the name alone let a directive open a sentence and exempt the whole comment."""
        for line, expected in (
            ("# nosec B404\n", []),
            ("# hadolint ignore=DL3008\n", []),
            (
                "# nosec The value is read once, since the second read can disagree.\n",
                ["comment-added"],
            ),
            ("# hadolint cannot read this stage, so the pin is inline.\n", ["comment-added"]),
            # Unpunctuated, so the sentence half cannot be what reports these.
            # The name has to open the body, and `search` in place of `match` exempts them.
            (
                "# The pyright: ignore form is written per line rather than per file\n",
                ["comment-added"],
            ),
            (
                "# A nosec marker would silence the whole call rather than this one\n",
                ["comment-added"],
            ),
            # A reason written as an argument is exempt.
            # The same reason punctuated as a sentence is not, which is one test reading one body.
            ("# nosec B608 - the query is parameterized\n", []),
            ("# nosec B608 - the query is parameterized.\n", ["comment-added"]),
            ("# checkov:skip=CKV_DOCKER_2:The orchestrator handles it\n", []),
            ("# checkov:skip=CKV_DOCKER_2:The orchestrator handles it.\n", ["comment-added"]),
        ):
            with self.subTest(line=line.strip()):
                self.assertEqual(expected, self.kinds(line, {"comment-added"}, name="tool.py"))

    def test_a_python_metadata_block_is_an_instruction_to_a_tool(self) -> None:
        """A PEP 723 block, opener through closer, which `uv` reads rather than a person.

        The exemption is the closed block alone. A prose line after the closer still reports, and
        so does each line under an opener nothing closes, or one the block's line form breaks.
        """
        block = '# /// script\n# requires-python = ">=3.13"\n# dependencies = ["bleak"]\n# ///\n'
        after = "# The value is read once here.\nvalue = 1\n"
        self.assertEqual([], self.kinds(block + "value = 1\n", {"comment-added"}, name="tool.py"))
        self.assertEqual(
            [(5, "comment-added")],
            [
                (n, kind)
                for n, kind, _ in prose_lint.check_file(
                    self._write(block + after, "tool.py"), {"comment-added"}
                )
            ],
        )
        for label, text, name in (
            ("unclosed", '# /// script\n# requires-python = ">=3.13"\nvalue = 1\n', "tool.py"),
            ("off form", '# /// script\n#requires-python = ">=3.13"\n# ///\n', "tool.py"),
            ("not python", '# /// script\n# requires-python = ">=3.13"\n# ///\n', "tool.sh"),
            ("not script", '# /// notes\n# requires-python = ">=3.13"\n# ///\n', "tool.py"),
        ):
            with self.subTest(case=label):
                found = prose_lint.check_file(self._write(text, name), {"comment-added"})
                self.assertEqual([1, 2], [n for n, _, _ in found])

    def test_no_comment_rule_reads_a_python_metadata_block(self) -> None:
        """The block leaves the comment unit before any rule runs, so no rule needs its own skip.

        A long dependency list read as one sentence, and a package spelled the British way, each
        reported. The same text in a shell file still does, which is what makes the empty list mean
        something.
        """
        deps = "".join(f'#   "package-{n}",\n' for n in range(30))
        text = f'# /// script\n# dependencies = [\n#   "colour",\n{deps}# ]\n# ///\nvalue = 1\n'
        rules = {name for name, (_, kinds) in prose_lint.RULE_TABLE.items() if "comment" in kinds}
        self.assertEqual([], self.kinds(text, rules, name="tool.py"))
        self.assertLessEqual(
            {"sentence-length", "spelling"}, set(self.kinds(text, rules, name="tool.sh"))
        )

    def test_a_reference_and_a_key_are_not_prose(self) -> None:
        for line in ("# https://example.invalid/spec\n", "# ignore:\n"):
            with self.subTest(line=line.strip()):
                self.assertEqual([], self.kinds(line, {"comment-added"}, name="tool.py"))

    def test_a_powershell_help_block_is_a_documentation_comment(self) -> None:
        """`.SYNOPSIS` is a keyword no author may delete, and the rule reported it as prose.

        PowerShell documents two help forms. The `<# ... #>` block is read as documentation here,
        the way `///` is in C#. The `#` form is read as the ordinary comment lines it is written as,
        which the last case pins. That is because telling it from a remark needs a second grammar in
        a rule that holds none.
        """
        # Written so `comment-wrap` has something to find here.
        # That is what makes the second assertion prove the skip is this rule's own.
        block = (
            "<#\n"
            ".SYNOPSIS\n"
            "Returns the thing the caller asked for\n"
            "once the store has answered.\n"
            "#>\n"
            "param()\n"
        )
        self.assertEqual([], self.kinds(block, {"comment-added"}, name="Tool.ps1"))
        self.assertEqual(["comment-wrap"], self.kinds(block, {"comment-wrap"}, name="Tool.ps1"))
        # An ordinary remark is not documentation, so the rule still reads it, after a block too.
        # A marker inside a string is not an opener, which two hand-written scans each missed.
        # The first stood the rule down to end of file, the second to the next block's terminator.
        for name, text in (
            ("alone", "# The store is read once, since a second read can disagree.\nparam()\n"),
            ("after a block", "<#\n.SYNOPSIS\nDoc.\n#>\n# The store is read once here.\n"),
            ("after a one-line block", "<# .SYNOPSIS Doc. #>\n# The store is read once here.\n"),
            ("under an opener in a string", "$p = '<#'\n# The store is read once here.\n"),
            ("under an opener in a here-string", "$s = @'\n<#\n'@\n# The store is read once.\n"),
            (
                "between an opener in a string and a later block",
                "$m = '<#'\n# The marker is written out here.\n<#\n.SYNOPSIS\nDoc.\n#>\n",
            ),
            ("after a stray closer", "# The store is read once here.\n#>\nparam()\n"),
            (
                "past an opener inside a block",
                "<#\n.SYNOPSIS\nUse <# to open.\n#>\n# The store is read once here.\n",
            ),
            (
                "on a line naming both markers",
                "# A block is written <# like this #> above a function.\n",
            ),
        ):
            with self.subTest(case=name):
                self.assertEqual(
                    ["comment-added"], self.kinds(text, {"comment-added"}, name="Tool.ps1")
                )
        # An opener that never closes puts the rest of the file inside a comment, which is what
        # PowerShell itself reads there, so the rule follows the parser rather than guessing.
        self.assertEqual(
            [], self.kinds("<#\n# The store is read once here.\n", {"comment-added"}, name="T.ps1")
        )
        # The `#` help form is reported, deliberately rather than by oversight.
        # It is a run of comment lines, and the label is what a change writing one carries.
        hash_help = "# .SYNOPSIS\n# Returns the thing the caller asked for.\nfunction G {}\n"
        self.assertEqual(
            ["comment-added", "comment-added"],
            self.kinds(hash_help, {"comment-added"}, name="T.ps1"),
        )

    def test_markdown_is_out_of_scope(self) -> None:
        """Markdown prose is the document, and its HTML comments are markers a tool matches."""
        text = "<!-- The section below is generated. -->\n\nOrdinary prose.\n"
        self.assertEqual([], self.kinds(text, {"comment-added"}, name="doc.md"))

    def test_a_file_that_carries_no_comments_is_left_alone(self) -> None:
        self.assertEqual([], self.kinds("a,b\n1,2\n", {"comment-added"}, name="data.csv"))

    def test_a_line_that_looks_like_a_fence_does_not_silence_the_rule(self) -> None:
        """One unbalanced fence line suppressed every comment after it, in a refusing gate.

        A fence is a Markdown construct and Markdown is out of scope, so the rule reads a file's
        comments as its own syntax defines them. Reached here through a heredoc, which is where a
        code or config file holds such a line.
        """
        text = "cat <<EOF\n```\nEOF\n" + self.PROSE
        self.assertEqual(["comment-added"], self.kinds(text, {"comment-added"}, name="tool.sh"))

    def test_a_python_file_that_does_not_parse_keeps_its_strings_strings(self) -> None:
        """The lexer reads a half-written file, and a `#` inside its docstring stays string text."""
        self.assertEqual(
            [], self.kinds("x = (1\n" + self.DOCSTRING, {"comment-added"}, name="bad.py")
        )

    def test_this_rule_reads_a_python_suffix_in_either_case(self) -> None:
        """A case-insensitive filesystem hands the same file back under either spelling."""
        for name in ("mixed.py", "mixed.PY"):
            with self.subTest(name=name):
                self.assertEqual([], self.kinds(self.DOCSTRING, {"comment-added"}, name=name))

    def test_a_known_tool_directive_is_not_prose(self) -> None:
        """Deleting one changes what the file does, which the rule's first remedy would have done."""
        for line in (
            "# syntax=docker/dockerfile:1\n",
            "# fmt: off\n",
            "# pragma: no cover\n",
            "# nosec B404\n",
            "# yaml-language-server: $schema=https://example.invalid/s.json\n",
            "# renovate: datasource=github-releases depName=owner/name\n",
            "value = read()  # fmt: skip\n",
            "value = read()  # pyright: ignore[reportUnknownMemberType]\n",
            "# isort: skip_file\n",
            "# codespell:ignore fo\n",
            "value = read()  # doctest: +SKIP\n",
        ):
            with self.subTest(line=line.strip()):
                self.assertEqual([], self.kinds(line, {"comment-added"}, name="tool.py"))

    def test_the_buildkit_check_directive_passes_both_scan_modes(self) -> None:
        """Deleting the BuildKit `check=` line changes the build, so it is not prose in either mode.

        Capitalizing it would quiet only `comment-case`, and `comment-added` would still ask for
        the deletion. The prose line is the control, showing each mode does judge line 1 here. The
        stand-down is pinned off, so a developer's exported one cannot drop `comment-added`.
        """
        self.stand_down_setup()
        self.enterContext(mock.patch.dict(os.environ, {"PROSE_ALLOW_COMMENTS": ""}))
        dockerfile = self.tmp / "Dockerfile"
        for line, case_code, added_code in (
            ("# check=skip=CopyIgnoredFile\n", 0, 0),
            ("# the base image is read once.\n", 1, 1),
        ):
            dockerfile.write_text(line + "\nFROM scratch\n", encoding="utf-8")
            with (
                self.subTest(line=line.strip()),
                mock.patch.object(prose_lint, "discover", return_value=[dockerfile]),
                mock.patch.object(prose_lint, "changed_lines", return_value={"Dockerfile": {1}}),
            ):
                whole = prose_lint.main(["--check", "comment-case", str(self.tmp)])
                diff = prose_lint.main(
                    ["--check", "comment-added", "--diff", "HEAD", str(self.tmp)]
                )
                self.assertEqual((case_code, added_code), (whole, diff))

    def test_the_rule_list_says_what_the_rule_does(self) -> None:
        """`--summary` and `--help` print this line, and it said the rule fires on an addition.

        A diff counts a modified line as an added one, so a reworded comment is reported. A reader
        told otherwise by the rule list meets the finding without expecting it.
        """
        self.assertIn("adds or edits", prose_lint.RULES["comment-added"])
        findings = prose_lint.check_file(
            self._write(self.PROSE, "tool.py"), {"comment-added"}, None
        )
        self.assertIn("adds or edits", findings[0][2])

    def test_the_rule_runs_by_default(self) -> None:
        """A rule outside DEFAULT_RULES reads as enforced while nothing runs it."""
        self.assertIn("comment-added", prose_lint.DEFAULT_RULES)
        self.assertIn("comment-added", prose_lint.RULES)

    def test_the_message_names_the_label_that_stands_it_down(self) -> None:
        """A finding a reader cannot act on is a finding that gets worked around.

        The label is looked for as the quoted name the message builds from the constant. That is
        because the bare word also appears in the message's closing clause and matched there
        instead.
        """
        findings = prose_lint.check_file(
            self._write(self.PROSE, "tool.py"), {"comment-added"}, None
        )
        self.assertIn(repr(prose_lint.COMMENT_LABEL_NAME), findings[0][2])
        self.assertIn(prose_lint.COMMENT_ENV_NAME, findings[0][2])
        # The flag belongs beside them, since the message prints on a run by hand too.
        # There no pull request carries a label, and a variable is the clumsier way to pass one.
        self.assertIn("--allow-comments", findings[0][2])

    def test_without_a_diff_the_rule_stands_down_and_says_so(self) -> None:
        """Read over a whole tree it would report every comment the repository already holds.

        The environment override is cleared for this case. That is because the note it prints is the
        other stand-down's. It is also because the docs tell a developer to export that variable.
        """
        self.stand_down_setup()
        self.enterContext(mock.patch.dict(os.environ, {"PROSE_ALLOW_COMMENTS": ""}))
        with mock.patch.object(prose_lint, "discover", return_value=[self.bait]):
            self.assertEqual(0, prose_lint.main(["--check", "comment-added", str(self.tmp)]))
        self.assertIn("comment-added is not checked without --diff", self.err.getvalue())

    def test_a_value_spelled_false_does_not_stand_the_rule_down(self) -> None:
        """The composite action's input reads `true`, so mirroring it here turned the rule off."""
        self.stand_down_setup()
        self.bait.write_text("# A comment line nobody asked for.\n", encoding="utf-8")
        for value, expected in (
            ("false", 1),
            ("0", 1),
            ("off", 1),
            ("no", 1),
            (" false ", 1),
            ("False", 1),
            ("1", 0),
            ("yes", 0),
            ("true", 0),
        ):
            with (
                self.subTest(value=value),
                mock.patch.dict(os.environ, {"PROSE_ALLOW_COMMENTS": value}),
                mock.patch.object(prose_lint, "discover", return_value=[self.bait]),
                mock.patch.object(prose_lint, "changed_lines", return_value={"tool.py": {1}}),
            ):
                code = prose_lint.main(
                    ["--check", "comment-added", "--diff", "HEAD", str(self.tmp)]
                )
                self.assertEqual(expected, code)

    def test_the_override_stands_it_down_and_names_the_label(self) -> None:
        """The local escape is not the one CI honors, so the note says which is which."""
        self.stand_down_setup()
        with (
            mock.patch.object(prose_lint, "discover", return_value=[self.bait]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"tool.py": {1}}),
        ):
            code = prose_lint.main(
                ["--check", "comment-added", "--allow-comments", "--diff", "HEAD", str(self.tmp)]
            )
        self.assertEqual(0, code)
        note = self.err.getvalue()
        self.assertIn("stood down by --allow-comments", note)
        # The quoted name, since the bare word is a substring of the flag named on the same line.
        self.assertIn(repr(prose_lint.COMMENT_LABEL_NAME), note)
        self.assertIn(f"clears {prose_lint.COMMENT_ENV_NAME}", note)

    def test_an_unlabeled_change_fails_on_the_comment_it_adds(self) -> None:
        self.label_setup()
        result = run_prose_gate_action(self.root)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("tool.py:1: comment-added", result.stdout)

    def test_a_labeled_change_passes_and_the_run_says_it_stood_down(self) -> None:
        self.label_setup()
        result = run_prose_gate_action(self.root, ALLOW_COMMENTS="true")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("stands down", result.stdout)

    def test_anything_other_than_true_runs_the_gate(self) -> None:
        """A label expression that matched nothing renders false, and so does a misspelled input."""
        self.label_setup()
        for value in ("false", "", "True", "yes"):
            with self.subTest(value=value):
                result = run_prose_gate_action(self.root, ALLOW_COMMENTS=value)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)

    def test_a_code_edit_beside_a_comment_reports_that_comment(self) -> None:
        """The rule's stated cost, asserted rather than left to be discovered.

        `git diff --unified=0` counts a modified line as an added one, so re-indenting a comment
        that opens its line puts it in scope. The label is the remedy, the same one a wanted
        comment takes. A trailing comment is out of scope for a different reason, which
        `test_only_a_comment_that_opens_its_line_is_read` carries.
        """
        self.label_setup()
        held = "# The upper limit is fixed by the protocol.\nLIMIT = 1\n"
        (self.root / "held.py").write_text(held, encoding="utf-8")
        self.label_git("add", "-A")
        self.label_git("commit", "-qm", "held")
        (self.root / "held.py").write_text(
            "if True:\n    # The upper limit is fixed by the protocol.\n    LIMIT = 1\n",
            encoding="utf-8",
        )
        result = run_prose_gate_action(self.root)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("held.py:2: comment-added", result.stdout)

    def test_a_comment_the_change_does_not_touch_is_not_reported(self) -> None:
        """The diff scope is the whole of what narrows this rule, so it is asserted directly."""
        self.label_setup()
        (self.root / "held.py").write_text(
            "# The upper limit is fixed by the protocol.\nLIMIT = 1\n", encoding="utf-8"
        )
        self.label_git("add", "-A")
        self.label_git("commit", "-qm", "held")
        (self.root / "held.py").write_text(
            "# The upper limit is fixed by the protocol.\nLIMIT = 2\n", encoding="utf-8"
        )
        result = run_prose_gate_action(self.root)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_the_environment_override_reaches_a_caller_with_no_flag_to_pass(self) -> None:
        """A hook entry is one command string, and a downstream one runs this file from the hub.

        Deleting the whole environment stand-down passed the suite before this case existed, and it
        is the only local escape there is.
        """
        self.label_setup()
        result = subprocess.run(
            [
                sys.executable,
                str(PROSE_GATE_ACTION.parent / "prose_lint.py"),
                ".",
                "--diff",
                "HEAD",
                "--check",
                "comment-added",
            ],
            cwd=self.root,
            env=os.environ | {"PROSE_ALLOW_COMMENTS": "1", "PYTHONIOENCODING": "utf-8"},
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        # The naming clause, since the variable is also named in the note's closing sentence.
        self.assertIn(f"stood down by {prose_lint.COMMENT_ENV_NAME}", result.stderr)

    def test_the_action_clears_the_environment_override(self) -> None:
        """Otherwise a runner's own environment decides a pull request the label was meant to.

        Deleting the action's `unset` passed the suite before this case existed. An org-level `env:`
        would then disarm the gate on every pull request while the run still exits 0.
        """
        self.label_setup()
        result = run_prose_gate_action(self.root, PROSE_ALLOW_COMMENTS="1")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("tool.py:1: comment-added", result.stdout)

    def test_the_workflow_reads_the_label_the_fleet_declares(self) -> None:
        """Four surfaces name this label, and a rename that misses one silently disarms it."""
        self.label_setup()
        labels: list[dict[str, Any]] = json.loads(FLEET_LABELS.read_text(encoding="utf-8"))
        declared = {label["name"] for label in labels}
        self.assertIn(prose_lint.COMMENT_LABEL_NAME, declared)
        step = yaml_step(
            VALIDATE_TASK_WORKFLOW.read_text(encoding="utf-8"), "Read comments label step"
        )
        self.assertEqual("comments-label", yaml_value(step, "id"))
        self.assertEqual(
            "${{ contains(github.event.pull_request.labels.*.name, "
            f"'{prose_lint.COMMENT_LABEL_NAME}') }}}}",
            yaml_value(step, "env", "PAYLOAD_LABELED"),
        )
        self.assertEqual(
            ("0", "labeled=true"),
            run_comments_label_step(prose_lint.COMMENT_LABEL_NAME + "\n", "false")[:2],
        )

    def test_the_action_delivers_its_input_to_the_script(self) -> None:
        """The harness feeds the variable, so nothing else reads the action's own wiring.

        Two mutations survived the whole suite before this:

        - Deleting the `env:` mapping, after which the label and the promotion stand-down never
          reach the gate and a labeled pull request is still refused.
        - Flipping the input's default to `'true'`. Any caller that omits the input then has the
          rule stood down on every run and says nothing.

        Both are read off the structure, since a substring match over the file also passed with the
        `env:` entry commented out.
        """
        self.label_setup()
        action = PROSE_GATE_ACTION.read_text(encoding="utf-8")
        self.assertEqual(
            "${{ inputs.allow-comments }}",
            yaml_value(yaml_step(action, "Check prose step"), "env", "ALLOW_COMMENTS"),
        )
        self.assertEqual("'false'", yaml_value(action, "inputs", "allow-comments", "default"))

    def test_the_stand_down_is_the_whole_expression_the_workflow_carries(self) -> None:
        """Asserted whole, since a fragment of it left two disarming mutations green.

        Flipping the `||` to `&&` refuses every labeled pull request, and passed while this read one
        fragment. It is read under the prose step's own `with:`. That is because the same line moved
        to a sibling step passed a substring match while the gate fell back to the input's default.
        The promotion's own terms live in the stand-down step, whose cases run its script.
        """
        self.label_setup()
        step = yaml_step(VALIDATE_TASK_WORKFLOW.read_text(encoding="utf-8"), "Check prose step")
        self.assertEqual(
            "${{ steps.comments-label.outputs.labeled == 'true' || "
            "steps.comment-stand-down.outputs.stand-down == 'true' }}",
            yaml_value(step, "with", "allow-comments"),
        )

    def test_the_promotion_stands_down_only_on_the_release_model(self) -> None:
        """An operational promotion may be the first review its lines get, so the rule runs there.

        Each row after the first varies the release promotion that stands down. So dropping any one
        term of the test, the workflow model's above all, turns a row green that must stay red.
        """
        self.label_setup()
        promotion = {
            "HEAD_REPOSITORY": "example/widget",
            "REPOSITORY": "example/widget",
            "HEAD_REF": "develop",
            "BASE_REF": "main",
            "DEFAULT_BRANCH": "main",
        }
        for label, model, changed, expected in (
            ("release promotion", "release", {}, "true"),
            ("operational promotion", "operational", {}, "false"),
            ("feature branch into main", "release", {"HEAD_REF": "feature/widget"}, "false"),
            ("fork branch named develop", "release", {"HEAD_REPOSITORY": "fork/widget"}, "false"),
            ("develop into another base", "release", {"BASE_REF": "next"}, "false"),
            (
                "a push, carrying no pull request",
                "release",
                {"HEAD_REPOSITORY": "", "HEAD_REF": "", "BASE_REF": ""},
                "false",
            ),
        ):
            with self.subTest(label):
                code, output, log = run_comment_stand_down_step(model, promotion | changed)
                self.assertEqual(("0", f"stand-down={expected}"), (code, output), log)
                self.assertIn(f"Workflow model: {model}", log)

    def test_only_the_release_model_stands_the_promotion_down(self) -> None:
        """A value other than `release` runs the rule, so a misspelling reports comments rather than hiding them."""
        self.label_setup()
        promotion = {"HEAD_REPOSITORY": "example/widget", "HEAD_REF": "develop", "BASE_REF": "main"}
        for model in ("", "Release", "release ", "operational"):
            with self.subTest(model=model):
                code, output, log = run_comment_stand_down_step(model, promotion)
                self.assertEqual(("0", "stand-down=false"), (code, output), log)

    def test_the_stand_down_step_reads_the_caller_s_declared_model(self) -> None:
        """The harness feeds the variables, so nothing else reads the step's own wiring.

        The default is pinned too, since a caller declaring nothing is a release repository by the
        registry's own default. Flipping it would run the rule on every promotion such a caller opens.
        """
        self.label_setup()
        text = VALIDATE_TASK_WORKFLOW.read_text(encoding="utf-8")
        step = yaml_step(text, "Resolve comment stand-down step")
        self.assertEqual("comment-stand-down", yaml_value(step, "id"))
        for name, expression in (
            ("WORKFLOW_MODEL", "inputs.workflow-model"),
            ("HEAD_REPOSITORY", "github.event.pull_request.head.repo.full_name"),
            ("REPOSITORY", "github.repository"),
            ("HEAD_REF", "github.head_ref"),
            ("HEAD_SHA", "github.event.pull_request.head.sha"),
            ("BASE_REF", "github.base_ref"),
            ("DEFAULT_BRANCH", "github.event.repository.default_branch"),
        ):
            self.assertEqual(f"${{{{ {expression} }}}}", yaml_value(step, "env", name), name)
        self.assertEqual(
            "release",
            yaml_value(text, "on", "workflow_call", "inputs", "workflow-model", "default"),
        )

    def test_the_structure_reader_sees_only_a_live_entry_under_its_own_step(self) -> None:
        """The two mutations the substring matches let through, against the reader the cases use."""
        self.label_setup()
        steps = (
            "steps:\n"
            "  - name: Gate step\n"
            "    env:\n"
            "      # FLAG: on\n"
            "      OTHER: off\n"
            "    with:\n"
            "      base: main\n"
            "  - name: Sibling step\n"
            "    with:\n"
            "      flag: on\n"
        )
        gate = yaml_step(steps, "Gate step")
        self.assertIsNone(yaml_value(gate, "env", "FLAG"))
        self.assertEqual("off", yaml_value(gate, "env", "OTHER"))
        self.assertIsNone(yaml_value(gate, "with", "flag"))
        self.assertEqual("main", yaml_value(gate, "with", "base"))
        self.assertEqual("on", yaml_value(yaml_step(steps, "Sibling step"), "with", "flag"))

    def test_the_label_is_read_live_rather_than_off_the_payload(self) -> None:
        """The payload is a snapshot from the event, which a label applied after it never reaches.

        The live answer wins in both directions. So a payload that predates the label, or one that
        predates its removal, decides nothing while the read succeeds. It ignores case, as the
        payload's contains() does. The log line is the one the skills tell a driver to look for. The
        harness sets the labels path and stubs gh, so the step's own path and token are read off the
        step itself.
        """
        self.label_setup()
        for live, payload, expected in (
            ("bug\ncomments\n", "false", "true"),
            ("Comments\n", "false", "true"),
            ("bug\n", "true", "false"),
            ("", "true", "false"),
            ("comments-wanted\n", "false", "false"),
        ):
            with self.subTest(live=live, payload=payload):
                code, output, log, called = run_comments_label_step(live, payload)
                self.assertEqual(("0", f"labeled={expected}"), (code, output), log)
                self.assertIn("Read the pull request's labels live", log)
                self.assertIn("repos/example/widget/issues/7/labels", called)
                self.assertIn("--paginate", called)
                self.assertIn(".[].name", called)
        step = yaml_step(
            VALIDATE_TASK_WORKFLOW.read_text(encoding="utf-8"), "Read comments label step"
        )
        self.assertEqual("${{ github.token }}", yaml_value(step, "env", "GH_TOKEN"))
        self.assertEqual(
            "repos/${{ github.repository }}/issues/${{ github.event.pull_request.number }}/labels",
            yaml_value(step, "env", "LABELS_PATH"),
        )

    def test_a_failed_read_falls_back_to_the_payload_and_says_so(self) -> None:
        """A token that cannot read the labels keeps the payload's answer rather than a silent false."""
        self.label_setup()
        for payload in ("true", "false"):
            with self.subTest(payload=payload):
                code, output, log, _ = run_comments_label_step(None, payload)
                self.assertEqual(("0", f"labeled={payload}"), (code, output), log)
                self.assertIn("could not be read live", log)

    def test_the_lint_job_and_every_caller_here_grant_the_live_read(self) -> None:
        """A private repository serves the label read only to a token holding this scope.

        The lint job's own `permissions:` narrows the caller's grant, so it declares the scope too.
        A callee job naming a scope its caller withholds fails at startup, so each caller grants it.
        """
        workflow = VALIDATE_TASK_WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(
            "read", yaml_value(workflow, "jobs", "lint", "permissions", "pull-requests")
        )
        callers = []
        for directory in (
            VALIDATE_TASK_WORKFLOW.parent,
            REPO / "catalog" / "snippets" / "workflows",
        ):
            for path in sorted(directory.glob("*.yml")):
                for job, text in job_texts(path.read_text(encoding="utf-8")).items():
                    if "/validate-task.yml" in (yaml_value(text, job, "uses") or ""):
                        callers.append(f"{path.relative_to(REPO).as_posix()}:{job}")
                        with self.subTest(caller=callers[-1]):
                            self.assertEqual(
                                "read", yaml_value(text, job, "permissions", "pull-requests")
                            )
        self.assertGreaterEqual(len(callers), 5, callers)


class TestHubIdenticalCarriedCopy(unittest.TestCase):
    """A carried copy holding its hub canonical's bytes leaves its added comments to the hub's gate.

    Each case reads the canonicals the data file names from this checkout. So a case carries the
    comment lines the hub actually ships rather than a stand-in for them.
    """

    APPENDED = b"# A line this repository wrote.\n"

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "README.md").write_text("Base.\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *args: str) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.email=gate@example.invalid",
                "-c",
                "user.name=gate test",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    def canonicals(self) -> dict[str, bytes]:
        """Each carried key and its canonical's bytes, read from the data file rather than the code."""
        entries = prose_lint.BASE["hub_canonical"]
        return {key: (REPO / e["canonical"]).read_bytes() for key, e in entries.items()}

    def carry(self, key: str, data: bytes) -> None:
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self.git("add", "--", key)

    def gate(self) -> subprocess.CompletedProcess[str]:
        """The gate as a hook runs it, the environment stand-down cleared so the rule runs."""
        return subprocess.run(
            [
                sys.executable,
                str(PROSE_LINT_SCRIPT),
                ".",
                "--diff",
                "HEAD",
                "--check",
                "comment-added",
            ],
            cwd=self.root,
            env=os.environ | {prose_lint.COMMENT_ENV_NAME: "", "PYTHONIOENCODING": "utf-8"},
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )

    def test_an_identical_copy_passes_and_the_run_names_it(self) -> None:
        """A re-vendor the gate once refused, each carried copy adding its canonical's comments."""
        carried = self.canonicals()
        self.assertGreaterEqual(len(carried), 2, carried)
        for key, data in carried.items():
            self.carry(key, data)
        result = self.gate()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        for key, entry in prose_lint.BASE["hub_canonical"].items():
            with self.subTest(key=key):
                self.assertIn(f"comment-added skips {key}, ", result.stderr)
                self.assertIn(entry["canonical"], result.stderr)

    def test_a_copy_that_differs_is_still_checked(self) -> None:
        """One byte away from the canonical, the comment this repository wrote is its own."""
        for key, data in self.canonicals().items():
            self.carry(key, data + self.APPENDED)
        result = self.gate()
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertNotIn("comment-added skips", result.stderr)
        for key, data in self.canonicals().items():
            with self.subTest(key=key):
                last = data.count(b"\n") + 1
                self.assertIn(f"{key}:{last}: comment-added", result.stdout)

    def test_the_canonical_bytes_at_another_path_are_still_checked(self) -> None:
        """The skip is keyed to the carried path, so the same bytes anywhere else are this repository's."""
        self.carry("tools/hub_fetch_run.py", self.canonicals()["hub_fetch_run.py"])
        result = self.gate()
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("tools/hub_fetch_run.py:", result.stdout)
        self.assertNotIn("comment-added skips", result.stderr)

    def test_each_digest_is_its_canonical_as_this_checkout_holds_it(self) -> None:
        """A hook fetches the data file and never the canonical, so a stale digest skips nothing."""
        for key, entry in prose_lint.BASE["hub_canonical"].items():
            with self.subTest(key=key):
                digest = hashlib.sha256((REPO / entry["canonical"]).read_bytes()).hexdigest()
                self.assertEqual(
                    digest,
                    entry["sha256"],
                    f"set hub_canonical[{key!r}].sha256 in prose-gate.json to {digest}",
                )

    def test_no_canonical_is_its_own_carried_path(self) -> None:
        """Otherwise the hub's own edit of that file would match itself and skip its own comments."""
        for key, entry in prose_lint.BASE["hub_canonical"].items():
            with self.subTest(key=key):
                self.assertNotEqual(key, entry["canonical"])

    def test_every_other_rule_still_reads_an_identical_copy(self) -> None:
        """The skip is the hub's comments, so a rule other than `comment-added` still reports."""
        text = b"value=1\n# the value is read once.\n"
        canonical = {"canonical": "catalog/tool.sh", "sha256": hashlib.sha256(text).hexdigest()}
        self.carry("tool.sh", text)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {prose_lint.COMMENT_ENV_NAME: ""}),
            mock.patch.dict(prose_lint.HUB_CANONICAL, {"tool.sh": canonical}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = prose_lint.main(
                [
                    "--check",
                    "comment-added",
                    "--check",
                    "comment-case",
                    "--diff",
                    "HEAD",
                    str(self.root),
                ]
            )
        self.assertEqual(1, code, out.getvalue())
        self.assertIn("tool.sh:2: comment-case", out.getvalue())
        self.assertNotIn("comment-added", out.getvalue())

    def test_a_run_without_the_rule_names_no_skip(self) -> None:
        """A skip note beside the stand-down note would claim a rule the run never ran."""
        key, data = next(iter(self.canonicals().items()))
        self.carry(key, data)
        for args in (
            ["--check", "comment-added", "--allow-comments", "--diff", "HEAD"],
            ["--check", "comment-added"],
            ["--check", "comment-case", "--diff", "HEAD"],
        ):
            err = io.StringIO()
            with (
                self.subTest(args=args),
                mock.patch.dict(os.environ, {prose_lint.COMMENT_ENV_NAME: ""}),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(err),
            ):
                prose_lint.main([*args, str(self.root)])
                self.assertNotIn("comment-added skips", err.getvalue())

    HAND_CARRIED: ClassVar[dict[str, str]] = {
        ".husky/pre-commit": "catalog/snippets/husky/pre-commit",
        ".pre-commit-config.yaml": "catalog/snippets/pre-commit/.pre-commit-config.yaml",
    }

    def test_every_carried_file_holding_comments_has_its_canonical(self) -> None:
        """A carried file the data misses refuses a re-vendor of the hub's own comment edit.

        The expected set is read from the baseline manifest, its trees matched as `carry.py` matches
        them. Each verbatim check carrying a catalog snippet to the root adds that snippet. The two hook
        snippets STANDUP.md "Wire a local commit hook" carries outside the manifest are named in
        `HAND_CARRIED`, since no spec maps them. A path carried where the hub keeps it is left out,
        since it is its own canonical. Whether the gate reads comments in a file is the gate's own
        lexer choice for the carried path.
        """
        manifest: dict[str, Any] = json.loads(
            (REPO / "spec" / "files.json").read_text(encoding="utf-8")
        )
        carried: dict[str, str] = dict(self.HAND_CARRIED)
        for tree in manifest["trees"]:
            if tree["fidelity"] != "verbatim-tree":
                continue
            listed = subprocess.run(
                ["git", "-C", str(REPO), "ls-files", "-z", "--", tree["source"]],
                check=True,
                capture_output=True,
            ).stdout.decode("utf-8")
            for source in filter(None, listed.split("\0")):
                rel_path = source.removeprefix(tree["source"] + "/")
                if carry_module().included(rel_path, tree["include"]):
                    carried[f"{tree['target']}/{rel_path}"] = source
        for entry in manifest["baseline"]:
            if entry.get("fidelity") == "verbatim" and entry.get("whole"):
                carried[entry["path"]] = entry.get("reference", entry["path"])
        checks: dict[str, Any] = json.loads(
            (REPO / "spec" / "checks.json").read_text(encoding="utf-8")
        )
        for check in checks["checks"]:
            snippet = check.get("spec", "")
            if check["family"] == "verbatim" and snippet.startswith("catalog/snippets/"):
                carried[Path(snippet).name] = snippet
        self.assertIn("lib/fleet/sh/secrets.sh", carried)
        self.assertIn("hub_fetch_run.py", carried)
        pinned = prose_lint.BASE["hub_canonical"]
        for key, source in sorted(carried.items()):
            if key == source:
                continue
            text = (REPO / source).read_text(encoding="utf-8")
            units, _fenced, _plain = prose_lint.extract(Path(key), text)
            if not any(u.kind == "comment" and u.lines for u in units):
                continue
            with self.subTest(key=key):
                self.assertIn(key, pinned)
                self.assertEqual(source, pinned[key]["canonical"])


class TestHubMainIdenticalCopy(unittest.TestCase):
    """A file carried at the hub's own path is compared with the hub `main` copy, read live.

    The read is stubbed, so no case touches the network.
    """

    KEY = ".markdownlint-cli2.jsonc"
    MAIN = b'{\n  // The hub wrote this line.\n  "config": {}\n}\n'

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.git("commit", "-qm", "base", "--allow-empty")

    def git(self, *args: str) -> None:
        identity = (
            "user.email=gate@example.invalid",
            "user.name=gate test",
            "commit.gpgsign=false",
        )
        settings = [part for setting in identity for part in ("-c", setting)]
        subprocess.run(
            ["git", "-C", str(self.root), *settings, *args], check=True, capture_output=True
        )

    def gate(
        self, data: bytes, hub: bytes | Exception, *args: str, key: str = KEY
    ) -> tuple[int, str, str, mock.Mock]:
        """The gate over `data` at `key`, the hub answering `hub`: status, both streams, the read."""
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self.git("add", "--", key)
        read = mock.Mock(side_effect=[hub if isinstance(hub, Exception) else io.BytesIO(hub)])
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, {prose_lint.COMMENT_ENV_NAME: ""}),
            mock.patch.object(urllib.request, "urlopen", read),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = prose_lint.main(
                [*(args or ("--check", "comment-added", "--diff", "HEAD")), str(self.root)]
            )
        return code, out.getvalue(), err.getvalue(), read

    def test_a_copy_matching_hub_main_passes_and_the_run_names_it(self) -> None:
        code, out, err, read = self.gate(self.MAIN, self.MAIN)
        self.assertEqual((0, ""), (code, out), err)
        self.assertIn(f"comment-added skips {self.KEY}, ", err)
        read.assert_called_once_with(
            prose_lint.HUB_MAIN_URL + self.KEY, timeout=prose_lint.HUB_READ_TIMEOUT
        )

    def test_a_copy_one_byte_from_hub_main_is_still_checked(self) -> None:
        code, out, err, _ = self.gate(self.MAIN + b"\n", self.MAIN)
        self.assertEqual(1, code, err)
        self.assertIn(f"{self.KEY}:2: comment-added", out)
        self.assertNotIn("comment-added skips", err)

    def test_a_hub_edit_ahead_of_main_stays_gated(self) -> None:
        """A hub pull request into `develop` edits the comment while `main` holds the old one."""
        self.gate(self.MAIN, self.MAIN)
        self.git("commit", "-qm", "main")
        edited = self.MAIN.replace(b"wrote", b"rewrote")
        code, out, err, _ = self.gate(edited, self.MAIN)
        self.assertEqual(1, code, err)
        self.assertIn(f"{self.KEY}:2: comment-added", out)

    def test_a_failed_read_skips_nothing_and_says_why(self) -> None:
        for failure in (
            urllib.error.URLError("no route"),
            urllib.error.HTTPError("https://example.invalid", 404, "Not Found", Message(), None),
            TimeoutError("timed out"),
            http.client.IncompleteRead(b""),
            http.client.InvalidURL("bad port"),
        ):
            with self.subTest(failure=type(failure).__name__):
                code, out, err, _ = self.gate(self.MAIN, failure)
                self.assertEqual(1, code, err)
                self.assertIn(f"{self.KEY}:2: comment-added", out)
                self.assertIn(f"could not be read to compare it: {failure}", err)

    def test_every_other_rule_still_reads_a_matching_copy(self) -> None:
        text = self.MAIN.replace(b"The hub", b"the hub")
        checks = ("--check", "comment-added", "--check", "comment-case", "--diff", "HEAD")
        code, out, err, _ = self.gate(text, text, *checks)
        self.assertEqual(1, code, err)
        self.assertIn(f"{self.KEY}:2: comment-case", out)
        self.assertNotIn("comment-added", out)

    def test_the_hub_is_read_only_where_the_rule_reports_a_carried_path(self) -> None:
        """A private repository's own path is never sent, and a run with nothing to skip reads nothing."""
        diff = ("--check", "comment-added", "--diff", "HEAD")
        for data, args, key in (
            (self.MAIN, diff, "private/settings.jsonc"),
            (b"{}\n", diff, self.KEY),
            (self.MAIN, ("--check", "comment-added"), self.KEY),
            (self.MAIN, (*diff, "--allow-comments"), self.KEY),
            (self.MAIN, ("--check", "comment-case", "--diff", "HEAD"), self.KEY),
        ):
            with self.subTest(args=args, key=key):
                _, _, _, read = self.gate(data, self.MAIN, *args, key=key)
                read.assert_not_called()
                self.git("rm", "-qf", "--", key)

    def test_the_data_names_each_file_the_hub_carries_whole_at_its_own_path(self) -> None:
        """Markdown is left out, since the rule never reads it."""
        manifest: dict[str, Any] = json.loads(
            (REPO / "spec" / "files.json").read_text(encoding="utf-8")
        )
        same = {
            entry["path"]
            for entry in manifest["baseline"]
            if entry.get("whole") and entry.get("reference", entry["path"]) == entry["path"]
        }
        for tree in manifest["trees"]:
            if tree["source"] == tree["target"]:
                files = (p for p in (REPO / tree["source"]).rglob("*") if p.is_file())
                same |= {p.relative_to(REPO).as_posix() for p in files}
        expected = sorted(path for path in same if not path.endswith(".md"))
        self.assertEqual(expected, prose_lint.BASE["hub_same_path"])


class TestSentenceSplitRule(BaitCase):
    """The opt-in `sentence-split` rule on Markdown prose units."""

    def test_a_sentence_continuing_onto_the_next_line_is_flagged(self) -> None:
        self.assertEqual(
            ["sentence-split"],
            self.kinds("A sentence that keeps\ngoing onto the next line.\n", {"sentence-split"}),
        )

    def test_a_wrapped_code_span_continues_no_prose_line(self) -> None:
        """A span's second line is code, so only the prose line after it reads as a split."""
        path = self.tmp / "bait.md"
        path.write_text("See `git remote\nget-url` now and\nthen it ends.\n", encoding="utf-8")
        found = prose_lint.check_file(path, {"sentence-split"})
        self.assertEqual([(2, "sentence-split")], [(n, kind) for n, kind, _ in found])

    def test_a_span_wrapped_in_a_blockquote_keeps_the_quote_marker(self) -> None:
        """The marker is no span content, so the quoted line is still skipped as a quote."""
        text = "> See `git remote\n> get-url` now and\nthen it ends.\n"
        self.assertEqual([], self.kinds(text, {"sentence-split"}))

    def test_a_finished_sentence_does_not_continue(self) -> None:
        for text in (
            "One sentence.\nAnother sentence.\n",
            "A question?\nan answer follows.\n",
            "One sentence.\nA capital opens the next.\n",
        ):
            with self.subTest(text=text.split("\n")[1]):
                self.assertEqual([], self.kinds(text, {"sentence-split"}))

    def test_structure_is_not_a_wrapped_sentence(self) -> None:
        """A table row, a quote, a heading, and a link definition are not prose lines.

        A colon, a dash, or a pipe at the end of the previous line introduces what follows it. So
        the next line starts a new construct rather than continuing a sentence.
        """
        for text in (
            "| a | b |\n| c | d |\n",
            "> quoted line\n> continues here\n",
            "# Heading\nthe text below it.\n",
            "[ref]: ./a.md\n[other]: ./b.md\n",
            "The inputs are:\nthe first one.\n",
            "A line ending in a dash -\nthe continuation.\n",
        ):
            with self.subTest(text=text.split("\n")[0]):
                self.assertEqual([], self.kinds(text, {"sentence-split"}))

    def test_the_rule_is_markdown_only(self) -> None:
        """A source file's wrapped lines are code, which comment-wrap judges instead."""
        self.assertEqual(
            [],
            self.kinds(
                "a sentence that keeps\ngoing onto the next line.\n",
                {"sentence-split"},
                name="bait.py",
            ),
        )


class TestSentenceLengthRule(BaitCase):
    """The default `sentence-length` rule on Markdown blocks, comment runs, and docstrings."""

    def test_a_sentence_over_the_cap_is_flagged(self) -> None:
        over = self.sentence_of(prose_lint.SENTENCE_WORD_CAP + 1)
        self.assertEqual(["sentence-length"], self.kinds(over + "\n", {"sentence-length"}))

    def test_a_sentence_at_the_cap_passes(self) -> None:
        at_cap = self.sentence_of(prose_lint.SENTENCE_WORD_CAP)
        self.assertEqual([], self.kinds(at_cap + "\n", {"sentence-length"}))

    def test_each_sentence_on_a_line_is_judged_alone(self) -> None:
        """Two sentences sharing a line are two counts, never one joined span."""
        at_cap = self.sentence_of(prose_lint.SENTENCE_WORD_CAP)
        self.assertEqual([], self.kinds(f"{at_cap} {at_cap}\n", {"sentence-length"}))

    def test_an_inline_code_span_is_one_word(self) -> None:
        """Naming a symbol costs the sentence one word however long the symbol's name is."""
        span = "`" + " ".join(["token"] * prose_lint.SENTENCE_WORD_CAP) + "`"
        self.assertEqual([], self.kinds(f"The value {span} is read.\n", {"sentence-length"}))

    def test_an_escaped_backtick_opens_no_span(self) -> None:
        """Paired with the next real span's opener, it would hide every word between them."""
        over = self.sentence_of(prose_lint.SENTENCE_WORD_CAP + 5)
        text = f"Use \\` here. {over} End `x` now.\n"
        self.assertEqual(["sentence-length"], self.kinds(text, {"sentence-length"}))

    def test_a_quotation_is_one_word(self) -> None:
        """Quoted text is someone else's prose, so its length is not the author's finding."""
        quoted = '"' + " ".join(["word"] * prose_lint.SENTENCE_WORD_CAP) + '"'
        self.assertEqual([], self.kinds(f"The doc says {quoted} here.\n", {"sentence-length"}))

    def test_a_quotation_keeps_its_sentence_boundary(self) -> None:
        """A terminator closing a quotation still ends the sentence, so neighbors do not merge."""
        lead = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        text = f'{lead} said "stop right now." {lead} said nothing.\n'
        self.assertEqual([], self.kinds(text, {"sentence-length"}))

    def test_a_list_marker_is_not_a_word(self) -> None:
        at_cap = self.sentence_of(prose_lint.SENTENCE_WORD_CAP)
        for marker in ("-", "*", "+", "1.", "1)"):
            with self.subTest(marker=marker):
                self.assertEqual([], self.found_md(f"{marker} {at_cap}\n"))

    def test_a_wrapped_sentence_over_the_cap_is_flagged_where_it_starts(self) -> None:
        words = ["word"] * (prose_lint.SENTENCE_WORD_CAP + 6)
        one_line = " ".join(words) + "."
        wrapped = " ".join(words[:10]) + "\n" + " ".join(words[10:20]) + "\n"
        wrapped += " ".join(words[20:]) + "."
        expected = [(3, "sentence-length")]
        self.assertEqual(expected, self.found_md(f"Intro.\n\n{one_line}\n"))
        self.assertEqual(expected, self.found_md(f"Intro.\n\n{wrapped}\n"))

    def test_a_wrapped_sentence_within_the_cap_passes(self) -> None:
        words = ["word"] * 20
        self.assertEqual(
            [], self.found_md(" ".join(words[:10]) + "\n" + " ".join(words[10:]) + ".\n")
        )

    def test_short_sentences_across_a_line_break_are_judged_alone(self) -> None:
        lead = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        self.assertEqual([], self.found_md(f"{lead}.\n{lead}.\n"))

    def test_a_list_item_is_measured_with_its_continuation_lines(self) -> None:
        words = ["word"] * (prose_lint.SENTENCE_WORD_CAP + 6)
        item = "- " + " ".join(words[:15]) + "\n  " + " ".join(words[15:]) + ".\n"
        self.assertEqual([(2, "sentence-length")], self.found_md("Intro:\n" + item))

    def test_an_edit_to_a_continuation_line_flags_the_sentence(self) -> None:
        words = ["word"] * (prose_lint.SENTENCE_WORD_CAP + 6)
        text = "Intro.\n\n" + " ".join(words[:10]) + "\n" + " ".join(words[10:]) + ".\n"
        path = self.tmp / "bait.md"
        path.write_text(text, encoding="utf-8")
        found = prose_lint.check_file(path, {"sentence-length"}, allowed={4})
        self.assertEqual([4], [n for n, _, _ in found])
        self.assertEqual([], prose_lint.check_file(path, {"sentence-length"}, allowed={1}))

    def test_a_huge_digit_run_is_not_a_marker_and_does_not_crash(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        text = f"{half}\n{'1' * 5000}) {half}\n"
        self.assertEqual([(1, "sentence-length")], self.found_md(text))

    def test_a_wrapped_code_span_is_one_word(self) -> None:
        cap = prose_lint.SENTENCE_WORD_CAP
        lead = " ".join(["word"] * (cap - 3))
        text = f"{lead} `one\ntwo three four` end.\n"
        self.assertEqual([], self.found_md(text))

    def test_a_quote_mark_pairs_within_its_line(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        text = f'Cut 5" pipe {half}\n{half} and 6" pipe end.\n'
        self.assertEqual([(1, "sentence-length")], self.found_md(text))

    def test_a_sentence_starting_mid_line_is_reported_on_that_line(self) -> None:
        tail = f"Done. {' '.join(['word'] * 20)}\n{' '.join(['word'] * 10)}.\n"
        self.assertEqual([(2, "sentence-length")], self.found_md("Intro line.\n" + tail))

    def test_a_table_cell_over_the_cap_is_flagged_on_its_row(self) -> None:
        """A cell holds prose as a paragraph does, so its sentences meet the same cap."""
        over = self.sentence_of(prose_lint.SENTENCE_WORD_CAP + 1)
        table = f"| Name | Effect |\n| --- | --- |\n| `X` | {over} |\n"
        self.assertEqual([(3, "sentence-length")], self.found_md(table))
        header = f"| {over} | Effect |\n| --- | --- |\n| `X` | short |\n"
        self.assertEqual([(1, "sentence-length")], self.found_md(header))

    def test_each_table_cell_is_judged_alone(self) -> None:
        """Cells on one row are separate blocks, so two short cells never join into one sentence."""
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        table = f"| A | B |\n| --- | --- |\n| {half} | {half} |\n"
        self.assertEqual([], self.found_md(table))

    def test_a_source_line_that_is_not_a_comment_is_not_judged(self) -> None:
        """A source file's long code lines are code, which no sentence rule judges."""
        over = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP + 1))
        self.assertEqual([], self.kinds(f'x = "{over}."\n', {"sentence-length"}, name="bait.py"))

    def test_a_bare_run_checks_the_rule(self) -> None:
        """The cap gates by default, so a run nobody parameterized catches an over-cap sentence."""
        self.assertIn("sentence-length", prose_lint.DEFAULT_RULES)
        bait = self.tmp / "bait.md"
        words = ["alpha", "beta"] * prose_lint.SENTENCE_WORD_CAP
        bait.write_text(" ".join(words[: prose_lint.SENTENCE_WORD_CAP + 1]) + ".\n", "utf-8")
        out = io.StringIO()
        with (
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(1, prose_lint.main([]))
        self.assertIn(":1: sentence-length", out.getvalue())

    def test_an_over_cap_shell_comment_is_flagged(self) -> None:
        self.assertEqual(
            [(2, "sentence-length")], self.found(f"set -e\n# {self.over()}\nrun\n", "bait.sh")
        )

    def test_an_at_cap_shell_comment_passes(self) -> None:
        self.assertEqual([], self.found(f"set -e\n# {self.at_cap()}\nrun\n", "bait.sh"))

    def test_an_over_cap_yaml_comment_is_flagged(self) -> None:
        self.assertEqual(
            [(1, "sentence-length")], self.found(f"# {self.over()}\nname: value\n", "bait.yml")
        )

    def test_a_wrapped_sentence_is_counted_whole_and_reported_once(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f"x=1\n# {half}\n# {half}.\ny=2\n"
        self.assertEqual([(2, "sentence-length")], self.found(text, "bait.sh"))

    def test_a_gap_ends_the_block(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f"# {half}\nx=1\n# {half}.\n"
        self.assertEqual([], self.found(text, "bait.sh"))

    def test_a_code_span_in_a_comment_is_one_word(self) -> None:
        span = "`" + self.words(prose_lint.SENTENCE_WORD_CAP) + "`"
        self.assertEqual([], self.found(f"# The value {span} is read.\n", "bait.sh"))

    def test_the_diff_scope_drops_an_unchanged_sentence_and_keeps_a_changed_one(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f"# {self.over()}\nx=1\n# {half}\n# {half}.\n"
        self.assertEqual([], self.found(text, "bait.sh", allowed={2}))
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.sh", allowed={4}))

    def test_an_over_cap_docstring_sentence_is_flagged(self) -> None:
        text = f'def f() -> None:\n    """{self.over()}"""\n'
        self.assertEqual([(2, "sentence-length")], self.found(text, "bait.py"))

    def test_a_multiline_docstring_sentence_is_counted_whole(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f'def f() -> None:\n    """Summary.\n\n    {half}\n    {half}.\n    """\n'
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.py"))

    def test_a_blank_line_ends_a_docstring_paragraph(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f'def f() -> None:\n    """Summary.\n\n    {half}\n\n    {half}.\n    """\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_doctest_line_is_not_counted(self) -> None:
        text = (
            'def f() -> None:\n    """Summary.\n\n'
            f"    >>> print({self.words(prose_lint.SENTENCE_WORD_CAP + 1)})\n"
            '    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_an_indented_code_block_is_not_counted(self) -> None:
        text = f'def f() -> None:\n    """Summary.\n\n        {self.over()}\n    """\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_colon_line_opens_an_indented_command_block_that_is_not_counted(self) -> None:
        run = " ".join(["tool list item"] * 5)
        text = f'def f() -> None:\n    """Usage:\n        {run}\n        {run}\n    """\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_unpunctuated_docstring_bullets_are_separate_sentences(self) -> None:
        item = self.words(9)
        text = f'def f() -> None:\n    """Summary.\n\n    - {item}\n    - {item}\n    - {item}\n    """\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_unpunctuated_comment_bullets_are_separate_sentences(self) -> None:
        item = self.words(9)
        text = f"# Steps:\n#   - {item}\n#   - {item}\n#   - {item}\n"
        self.assertEqual([], self.found(text, "bait.sh"))

    def test_adjacent_docstrings_are_judged_apart(self) -> None:
        half = self.words(13)
        text = f'class C:\n    """{half}"""\n    def f(self): """{half}"""\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_tab_indented_docstring_code_block_is_not_counted(self) -> None:
        text = f'def f() -> None:\n\t"""Summary.\n\n\t\t{self.over()}\n\t"""\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_an_ellipsis_opening_prose_is_not_a_doctest(self) -> None:
        text = f'def f() -> None:\n    """Summary.\n\n    ... {self.over()}\n    """\n'
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.py"))

    def test_doctest_output_and_continuation_lines_are_not_counted(self) -> None:
        long = self.words(prose_lint.SENTENCE_WORD_CAP + 1)
        text = (
            'def f() -> None:\n    """Summary.\n\n    >>> x = (\n    ...     1)\n'
            f'    {long}\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_prose_resumes_after_a_docstring_code_block(self) -> None:
        text = (
            'def f() -> None:\n    """Summary.\n\n        code line\n\n'
            f'    {self.over()}\n    """\n'
        )
        self.assertEqual([(6, "sentence-length")], self.found(text, "bait.py"))

    def test_the_diff_scope_reaches_a_docstring_continuation_line(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f'def f() -> None:\n    """Summary.\n\n    {half}\n    {half}.\n    """\n'
        self.assertEqual([(5, "sentence-length")], self.found(text, "bait.py", allowed={5}))

    def test_a_trailing_comment_ends_the_block(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        self.assertEqual([], self.found(f"x=1 # {half}\n# {half}.\n", "bait.sh"))

    def test_a_non_prose_comment_ends_the_block(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f"# {half}\n# https://example.com/a\n# {half}.\n"
        self.assertEqual([], self.found(text, "bait.sh"))

    def test_a_single_quoted_and_a_raw_docstring_are_read(self) -> None:
        single = chr(39) * 3
        for opener in ("r" + single, single, 'r"""'):
            with self.subTest(opener=opener):
                text = f"def f() -> None:\n    {opener}{self.over()}{opener[-3:]}\n"
                self.assertEqual([(2, "sentence-length")], self.found(text, "bait.py"))

    def test_a_double_backtick_span_is_one_word(self) -> None:
        span = "``" + self.words(prose_lint.SENTENCE_WORD_CAP) + "``"
        self.assertEqual([], self.found(f"# The value {span} is read.\n", "bait.sh"))

    def test_capitalized_unpunctuated_comment_lines_are_separate_sentences(self) -> None:
        line = self.words(9)
        text = "".join(f"# Step {line}\n" for _ in range(4))
        self.assertEqual([], self.found(text, "bait.sh"))

    def test_sphinx_field_lines_are_separate_sentences(self) -> None:
        field = self.words(8)
        fields = "".join(f"    :param p{i}: {field}\n" for i in range(4))
        text = f'def f() -> None:\n    """Summary.\n\n{fields}    """\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_an_implicit_concatenation_in_a_docstring_code_block_is_one_docstring(self) -> None:
        code = "".join(f"        call_{i}(a, b, c, d, e, f, g, h)\n" for i in range(4))
        text = (
            'def f() -> None:\n    """Example::\n\n        msg = ("first "\n'
            f'               "second")\n{code}    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_numbered_comment_marker_is_not_a_word(self) -> None:
        text = f"# 1) {self.at_cap()}\n"
        self.assertEqual([], self.found(text, "bait.sh"))

    def test_a_python_comment_is_judged_too(self) -> None:
        self.assertEqual(
            [(1, "sentence-length")], self.found(f"# {self.over()}\nx = 1\n", "bait.py")
        )

    def test_a_list_marker_is_not_a_word_in_a_comment_or_docstring(self) -> None:
        for marker in ("-", "*", "+", "1.", "1)"):
            with self.subTest(marker=marker):
                comment = f"# Steps:\n#   {marker} {self.at_cap()}\n"
                self.assertEqual([], self.found(comment, "bait.sh"))
                doc = (
                    f'def f() -> None:\n    """Summary.\n\n    {marker} {self.at_cap()}\n    """\n'
                )
                self.assertEqual([], self.found(doc, "bait.py"))

    def test_a_column_zero_quote_line_does_not_split_a_module_docstring(self) -> None:
        half = self.words(13)
        text = f'"""{half} said "go"\n"stop" {half}.\n"""\n'
        self.assertEqual([(1, "sentence-length")], self.found(text, "bait.py"))

    def test_closing_quotes_on_the_last_code_line_set_no_indent_base(self) -> None:
        run = " ".join(["tool list item"] * 5)
        text = f'def f() -> None:\n    """Usage:\n        {run}\n        {run}"""\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_numpy_sections_are_structure_and_each_description_is_judged_alone(self) -> None:
        part = self.words(22) + "."
        text = (
            'def f(x: int, y: int) -> int:\n    """Summary.\n\n    Parameters\n'
            f"    ----------\n    x : int\n        {part}\n    y : int\n        {part}\n"
            '    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_numpy_description_over_the_cap_is_flagged_on_its_line(self) -> None:
        text = (
            'def f(x: int) -> int:\n    """Summary.\n\n    Parameters\n'
            f'    ----------\n    x : int\n        {self.over()}\n    """\n'
        )
        self.assertEqual([(7, "sentence-length")], self.found(text, "bait.py"))

    def test_a_numpy_second_paragraph_is_prose_not_code(self) -> None:
        text = (
            'def f(x: int) -> int:\n    """Summary.\n\n    Parameters\n'
            f'    ----------\n    x : int\n        Short.\n\n        {self.over()}\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_google_args_body_is_prose_and_the_name_lead_is_no_word(self) -> None:
        over = f'def f(x: int) -> int:\n    """Summary.\n\n    Args:\n        x: {self.over()}\n    """\n'
        self.assertEqual([(5, "sentence-length")], self.found(over, "bait.py"))
        lead_only = self.words(prose_lint.SENTENCE_WORD_CAP) + "."
        at_cap = f'def f(x: int) -> int:\n    """Summary.\n\n    Args:\n        x: {lead_only}\n    """\n'
        self.assertEqual([], self.found(at_cap, "bait.py"))

    def test_google_entries_are_judged_apart(self) -> None:
        part = self.words(20) + "."
        text = (
            'def f(x: int, y: int) -> int:\n    """Summary.\n\n    Args:\n'
            f'        x: {part}\n        y (int): {part}\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_google_examples_body_stays_code(self) -> None:
        text = (
            f'def f() -> None:\n    """Summary.\n\n    Examples:\n        {self.over()}\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_an_indented_run_under_a_colon_comment_is_not_prose(self) -> None:
        run = " ".join(["tool list item"] * 5)
        for name in ("bait.sh", "bait.py"):
            with self.subTest(name=name):
                self.assertEqual([], self.found(f"# Usage:\n#     {run}\n#     {run}\n", name))

    def test_an_indented_comment_run_without_a_colon_line_is_still_prose(self) -> None:
        half = self.words(13)
        self.assertEqual(
            [(1, "sentence-length")], self.found(f"# Intro {half}\n#     {half}.\n", "bait.sh")
        )

    def test_a_stray_carriage_return_does_not_crash_the_docstring_reader(self) -> None:
        text = 'x = 1  # a\rb\ndef f():\n    """Doc."""'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_docstring_opening_on_the_def_line_keeps_its_paragraphs_prose(self) -> None:
        text = f'class A:\n    def f(self): """Summary.\n\n        {self.over()}\n        """\n'
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.py"))

    def test_google_leads_with_stars_or_nested_types_are_no_words(self) -> None:
        for lead in ("*args", "**kw", "x (tuple(int, int))"):
            with self.subTest(lead=lead):
                text = f'def f() -> None:\n    """S.\n\n    Args:\n        {lead}: {self.at_cap()}\n    """\n'
                self.assertEqual([], self.found(text, "bait.py"))

    def test_google_parameters_and_return_headers_open_prose_sections(self) -> None:
        for header in ("Parameters", "Return", "Raise"):
            with self.subTest(header=header):
                text = f'def f() -> None:\n    """S.\n\n    {header}:\n        x: {self.over()}\n    """\n'
                self.assertEqual([(5, "sentence-length")], self.found(text, "bait.py"))

    def test_a_numpy_sentence_after_a_blank_line_is_prose(self) -> None:
        text = (
            'def f(x: int) -> int:\n    """S.\n\n    Parameters\n    ----------\n'
            f'    x : int\n        Short.\n\n    {self.over()}\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_yaml_snippet_under_a_colon_comment_is_code(self) -> None:
        text = f"# Add this step to the workflow file:\n#     - name: build\n#       run: {self.over()}\n"
        self.assertEqual([], self.found(text, "bait.sh"))

    def test_a_blank_comment_line_keeps_the_colon_block_open(self) -> None:
        run = " ".join(["tool list item"] * 9)
        self.assertEqual([], self.found(f"# Usage:\n#\n#     {run}\n", "bait.py"))

    def test_a_def_line_docstring_keeps_google_entries_and_code_blocks(self) -> None:
        entry = (
            f'class A:\n    def f(self, x): """Summary.\n\n        Args:\n            x: {self.at_cap()}\n'
            '        """\n'
        )
        self.assertEqual([], self.found(entry, "bait.py"))
        code = (
            'class A:\n    def f(self): """Summary.\n\n        Example:\n\n'
            f'            result = compute({self.words(26)})\n        """\n'
        )
        self.assertEqual([], self.found(code, "bait.py"))

    def test_a_def_line_docstring_numpy_description_is_checked(self) -> None:
        text = (
            'class A:\n    def f(self, x): """Summary.\n\n        Parameters\n        ----------\n'
            f'        x : int\n            {self.over()}\n        """\n'
        )
        self.assertEqual([(7, "sentence-length")], self.found(text, "bait.py"))

    def test_a_numpy_type_line_ending_in_a_period_still_ends_the_previous_entry(self) -> None:
        text = (
            'def f(x: int) -> int:\n    """S.\n\n    Parameters\n    ----------\n    x : int\n'
            f'        {self.words(20)}\n    alpha : float, optional.\n        Short.\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_wrapped_numpy_paragraph_at_the_entry_indent_is_prose(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n        The count.\n\n'
            f'    {half}\n    {half}.\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_colon_lead_in_ends_a_numpy_section_for_the_code_under_it(self) -> None:
        text = (
            'def f(x: int) -> int:\n    """S.\n\n    Parameters\n    ----------\n    x : int\n'
            f'        The value.\n\n    Call it like this::\n\n        result = compute({self.words(26)})\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_short_sentence_at_the_numpy_entry_indent_continues_the_paragraph(self) -> None:
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n        The count.\n\n'
            f'    {self.words(prose_lint.SENTENCE_WORD_CAP)}\n    more.\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_docstring_body_deeper_than_its_quotes_is_prose(self) -> None:
        text = (
            f'def f() -> None:\n    """\n        Summary.\n\n        {self.over()}\n        """\n'
        )
        self.assertEqual([(5, "sentence-length")], self.found(text, "bait.py"))

    def test_a_block_deeper_than_a_deep_docstring_body_stays_code(self) -> None:
        text = (
            'def f() -> None:\n    """\n        Summary.\n\n'
            f'            {self.over()}\n        """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_deep_docstring_colon_line_opens_a_code_block(self) -> None:
        text = (
            f'def f() -> None:\n    """\n        Usage:\n\n            {self.over()}\n        """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_non_prose_line_inside_a_comment_command_run_keeps_it_code(self) -> None:
        run = " ".join(["tool list item"] * 5)
        for middle in ("https://example.com/path", "key:"):
            with self.subTest(middle=middle):
                text = f"# Usage:\n#     first\n#     {middle}\n#     {run}\n#     {run}\n"
                self.assertEqual([], self.found(text, "bait.sh"))

    def test_a_block_comment_continuation_carries_its_indent(self) -> None:
        run = " ".join(["tool list item"] * 5)
        text = f"/* Usage:\n *     {run}\n *     {run}\n */\nint x;\n"
        self.assertEqual([], self.found(text, "bait.c"))
        bare = f"/* Usage:\n     {run}\n     {run}\n */\nint x;\n"
        self.assertEqual([], self.found(bare, "bait.c"))

    def test_a_block_comment_prose_continuation_is_still_counted(self) -> None:
        half = self.words(13)
        text = f"/* Intro\n *     {half}\n *     {half}.\n */\nint x;\n"
        self.assertEqual([(1, "sentence-length")], self.found(text, "bait.c"))

    def test_google_free_text_sections_are_prose(self) -> None:
        for header in ("Note", "Warning", "See Also", "Todo"):
            with self.subTest(header=header):
                text = f'def f() -> None:\n    """S.\n\n    {header}:\n        {self.over()}\n    """\n'
                self.assertEqual([(5, "sentence-length")], self.found(text, "bait.py"))

    def test_a_google_free_text_body_keeps_no_entry_lead_stripped(self) -> None:
        text = f'def f() -> None:\n    """S.\n\n    Note:\n        x: {self.at_cap()}\n    """\n'
        self.assertEqual([(5, "sentence-length")], self.found(text, "bait.py"))

    def test_code_deeper_than_a_free_text_body_stays_code(self) -> None:
        text = (
            'def f() -> None:\n    """S.\n\n    Note:\n        Call it like this:\n\n'
            f'            {self.over()}\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_numpy_prose_with_a_short_first_line_at_the_entry_indent_is_counted(self) -> None:
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n        The count.\n\n'
            f'    Short lead\n    {self.words(prose_lint.SENTENCE_WORD_CAP - 1)}.\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_numpy_bare_type_with_an_indented_description_stays_a_head(self) -> None:
        part = self.words(prose_lint.SENTENCE_WORD_CAP - 2) + "."
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n'
            f'        {part}\n    str\n        {part}\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_bare_comment_marker_gap_keeps_a_colon_block_open_outside_python(self) -> None:
        run = " ".join(["tool list item"] * 9)
        for name, mark in (("bait.sh", "#"), ("bait.js", "//"), ("bait.py", "#")):
            with self.subTest(name=name):
                self.assertEqual([], self.found(f"{mark} Usage:\n{mark}\n{mark}     {run}\n", name))

    def test_an_indented_block_comment_measures_a_bare_continuation_from_its_opener(self) -> None:
        text = f"  /* Steps:\n     {self.over()}\n  */\nint x;\n"
        self.assertEqual([(2, "sentence-length")], self.found(text, "bait.c"))

    def test_numpy_prose_followed_by_a_blank_and_a_deeper_block_is_counted(self) -> None:
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n        The count.\n\n'
            f'    {self.over()}\n\n        >>> f()\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_dedented_closing_quote_does_not_make_the_body_code(self) -> None:
        text = f'def f() -> None:\n    """Summary.\n\n    {self.over()}\n"""\n'
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.py"))

    def test_an_over_cap_summary_is_counted_when_the_body_is_left_of_the_quotes(self) -> None:
        text = f'class A:\n    def f(self) -> None:\n        """{self.over()}\n\n    Body line.\n        """\n'
        self.assertEqual([(3, "sentence-length")], self.found(text, "bait.py"))

    def test_a_block_continuation_left_of_the_opener_keeps_its_url_whole(self) -> None:
        path = self.tmp / "bait.c"
        path.write_text(
            "void f(void) {\n    foo(); /* See the spec at\n    https://example.com/spec#123 */\n}\n",
            encoding="utf-8",
        )
        self.assertEqual([], prose_lint.check_file(path, {"issue-ref"}))

    def test_a_numpy_list_of_bare_names_is_heads_not_one_sentence(self) -> None:
        names = "".join(f"    method_{i}\n" for i in range(prose_lint.SENTENCE_WORD_CAP + 1))
        text = f'class A:\n    """S.\n\n    Methods\n    -------\n{names}    """\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_bare_numpy_name_does_not_chain_onto_the_description_above(self) -> None:
        desc = self.words(prose_lint.SENTENCE_WORD_CAP)
        text = (
            'class A:\n    """S.\n\n    Attributes\n    ----------\n    shape : tuple\n'
            f'        {desc}\n    dtype\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_bare_numpy_type_before_a_blank_and_its_description_is_a_head(self) -> None:
        desc = self.words(prose_lint.SENTENCE_WORD_CAP)
        text = (
            'def f():\n    """S.\n\n    Returns\n    -------\n    x : int\n'
            f'        {desc}\n    ndarray\n\n        Other.\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_one_token_line_inside_numpy_entry_indent_prose_does_not_cut_the_sentence(
        self,
    ) -> None:
        head = "Returns\n    -------\n    int\n        The count.\n\n"
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        for token in ("several", "https://example.invalid/path", "fourteen,"):
            with self.subTest(token=token):
                text = (
                    f'def f() -> int:\n    """S.\n\n    {head}    {half}\n    {token}\n'
                    f'    {half}.\n    """\n'
                )
                self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_an_aligned_closer_does_not_lower_the_margin_of_a_quote_alone_docstring(self) -> None:
        text = f'"""\n    Summary.\n\n    {self.over()}\n"""\n'
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.py"))

    def test_a_numpy_multi_word_bare_type_before_a_blank_is_a_head(self) -> None:
        desc = self.words(prose_lint.SENTENCE_WORD_CAP - 1)
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n'
            f'        {desc}\n    numpy array\n\n        Other.\n    """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_numpy_unpunctuated_line_before_a_blank_and_code_stays_prose_after_prose(
        self,
    ) -> None:
        head = self.words(prose_lint.SENTENCE_WORD_CAP - 1)
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n        The count.\n\n'
            f'    {head}\n    more words\n\n        >>> f()\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_numpy_line_over_the_head_word_bound_is_prose(self) -> None:
        desc = self.words(prose_lint.SENTENCE_WORD_CAP - 1)
        long_line = self.words(7)
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n'
            f'        {desc}\n    {long_line}\n\n        More.\n    """\n'
        )
        self.assertEqual([(7, "sentence-length")], self.found(text, "bait.py"))

    def test_a_dedented_non_url_body_keeps_code_under_the_quotes_code(self) -> None:
        call = ", ".join(["arg"] * 28)
        text = f'def f():\n    """Summary.\n\nShort body.\n\n    call({call})\n"""\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_numpy_sentence_ending_in_a_closed_colon_over_code_is_prose(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP - 1)
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n        The count.\n\n'
            f'    {half}\n    as in `example:`\n        code()\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))

    def test_a_docstring_code_block_with_a_dedented_closer_stays_code(self) -> None:
        text = f'def f():\n    """Summary.\n\n        {self.over()}\n"""\n'
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_star_only_block_comment_line_is_a_gap_inside_a_colon_block(self) -> None:
        text = f"/* Usage:\n *\n *     {self.over()}\n */\nint x;\n"
        self.assertEqual([], self.found(text, "bait.c"))

    def test_a_star_only_line_still_ends_a_block_comment_paragraph(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP // 2 + 1)
        text = f"/* {half}\n *\n * {half}\n */\nint x;\n"
        self.assertEqual([], self.found(text, "bait.c"))

    def test_a_dedented_url_line_does_not_make_quote_column_prose_code(self) -> None:
        text = (
            f'def f():\n    """Summary.\n\n    {self.over()}\n\n'
            'https://example.invalid/path\n    """\n'
        )
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.py"))

    def test_a_deep_body_after_a_colon_summary_is_prose(self) -> None:
        text = f'def f():\n    """Do the thing as follows:\n\n        {self.over()}\n        """\n'
        self.assertEqual([(4, "sentence-length")], self.found(text, "bait.py"))

    def test_a_block_deeper_than_a_deep_body_after_a_colon_summary_stays_code(self) -> None:
        text = (
            'def f():\n    """Do the thing as follows:\n\n        Call it:\n\n'
            f'            {self.over()}\n        """\n'
        )
        self.assertEqual([], self.found(text, "bait.py"))

    def test_a_numpy_sentence_ending_in_a_colon_over_code_is_prose(self) -> None:
        half = self.words(prose_lint.SENTENCE_WORD_CAP - 1)
        text = (
            'def f() -> int:\n    """S.\n\n    Returns\n    -------\n    int\n        The count.\n\n'
            f'    {half}\n    as below:\n        code()\n    """\n'
        )
        self.assertEqual([(9, "sentence-length")], self.found(text, "bait.py"))


class TestHomePathRule(BaitCase):
    """The `home-path` rule and the runbook it exempts."""

    def runbook_setup(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def test_a_home_path_naming_a_person_is_flagged(self) -> None:
        for text in (
            f"See {NIX_HOME}/notes.txt for the log.\n",
            f"See {MAC_HOME}/notes.txt for the log.\n",
            f"See {WIN_HOME}\\notes.txt for the log.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertIn("home-path", self.kinds(text, {"home-path"}))

    def test_the_documentation_placeholder_is_not_a_finding(self) -> None:
        """The rule's own wording quotes these shapes to describe them, and must survive its gate.

        A real user segment is required. So the placeholder form does not match, and no exemption
        list has to carry the files that describe the rule. A stale exemption list is what turns a
        gate into a work list that damages correct documents.
        """
        for text in (
            "The shapes are `/home/<name>` and `C:\\Users\\<name>`.\n",
            "A path under `/Users/<name>` is the macOS form.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertNotIn("home-path", self.kinds(text, {"home-path"}))

    def test_a_container_account_is_not_a_personal_home(self) -> None:
        """`/home/vscode` is a fixed name a devcontainer image ships, so it names no environment.

        Every one of this repository's 15 home-path hits is this shape, from the devcontainer
        snippets and the doc describing them. So a rule without this exemption would open with a
        work list of 15 findings and no true positive among them.
        """
        for account in ("vscode", "runner", "root", "ubuntu", "node"):
            with self.subTest(account=account):
                self.assertNotIn(
                    "home-path",
                    self.kinds(f"Mounted at /home/{account}/.ssh here.\n", {"home-path"}),
                )

    def test_a_path_inside_a_fenced_block_is_still_a_finding(self) -> None:
        """A transcript pasted from a terminal is the exposure, and it arrives fenced.

        Every other prose rule skips a fenced block because it holds code rather than prose. This
        one reads it, since the rule gates a literal path rather than a sentence.
        """
        self.assertIn(
            "home-path", self.kinds(f"```text\n$ ls {NIX_HOME}/keys\n```\n", {"home-path"})
        )

    def test_a_path_in_a_config_value_is_still_a_finding(self) -> None:
        """A bind mount naming a real home is the exposure in its most consequential form."""
        self.assertIn(
            "home-path",
            self.kinds(
                f'{{ "target": "{NIX_HOME}/.ssh/id_ed25519.pub" }}\n', {"home-path"}, "a.json"
            ),
        )

    def test_a_relative_or_tilde_path_is_not_a_finding(self) -> None:
        """`~/.ssh` names no account, which is the form the docs are supposed to use."""
        for text in (
            "Copy `~/.ssh/id_ed25519.pub` into place.\n",
            f"The path `home/{BAIT_USER}` is relative.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertNotIn("home-path", self.kinds(text, {"home-path"}))

    def test_the_windows_branch_is_case_insensitive(self) -> None:
        """Windows filesystems are case-insensitive, so a pasted path may be any casing."""
        for form in (f"C:\\users\\{BAIT_USER}", f"c:\\USERS\\{BAIT_USER}"):
            with self.subTest(form=form):
                self.assertIn("home-path", self.kinds(f"See {form} here.\n", {"home-path"}))

    def test_the_posix_branch_stays_case_sensitive(self) -> None:
        """A lowercase `/users/` is the commonest REST path there is, and names no home.

        This is why the case-insensitive fix is scoped to the drive-letter branch rather than
        applied to the whole pattern. Widening it would flag every API route in every doc.
        """
        for text in (
            f"GET https://api.example.com/users/{BAIT_USER} returns the record.\n",
            f"The route is `/users/{BAIT_USER}` in the API.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertNotIn("home-path", self.kinds(text, {"home-path"}))

    def test_a_bare_drive_letter_is_not_a_shape(self) -> None:
        """Kept as a case because the backlog recorded it as one and the corpus rejected it.

        These are the two forms that made it unworkable: an escaped newline in a fixture, and a
        temporary directory in a string literal.
        """
        for text in ("key: 'jobs:\\n  a:'\n", 'var p = "C:\\tmp\\out";\n'):
            with self.subTest(text=text.strip()):
                self.assertNotIn("home-path", self.kinds(text, {"home-path"}))

    def test_the_rule_runs_by_default(self) -> None:
        """A rule outside DEFAULT_RULES reads as enforced while nothing runs it."""
        self.assertIn("home-path", prose_lint.DEFAULT_RULES)
        self.assertIn("home-path", prose_lint.RULES)

    def test_neither_source_file_carries_a_literal_home_path(self) -> None:
        """Both files are read by the rule they implement, so the bait is assembled.

        This is the same guarantee the tier tables carry for non-ASCII, and it is the reason the
        constants above exist. Written as literals, the gate would report its own definition and its
        own cases. The only repair would be an exemption naming these files, which is the
        stale-exemption shape that hands out a work list damaging correct documents.
        """
        for path in (REPO / "scripts" / "prose_lint.py", Path(__file__)):
            with self.subTest(source=path.name):
                found = prose_lint.check_file(path, {"home-path"})
                self.assertEqual([], found)

    def test_the_runbook_allows_a_literal_operator_path(self) -> None:
        """The operations runbook owns the literal path an operator types."""
        self.runbook_setup()
        bait = self.tmp / "OPERATIONS.md"
        bait.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")
        self.assertEqual([], prose_lint.check_file(bait, {"home-path"}, self.tmp))

    def test_a_nested_runbook_does_not_receive_the_exemption(self) -> None:
        """Only the repository-root runbook owns literal operator paths."""
        self.runbook_setup()
        bait = self.tmp / "docs" / "OPERATIONS.md"
        bait.parent.mkdir()
        bait.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")
        self.assertEqual(1, len(prose_lint.check_file(bait, {"home-path"}, self.tmp)))

    def test_another_file_still_reports_the_finding(self) -> None:
        """The exemption must not be the whole rule."""
        self.runbook_setup()
        bait = self.tmp / "runbook.md"
        bait.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
        ):
            self.assertEqual(1, prose_lint.main(["--check", "home-path"]))

    def test_a_configuration_payload_is_not_the_runbook(self) -> None:
        """The exemption names one file, so a payload holding a path still reports it."""
        self.runbook_setup()
        for parts in (("repo-config", "develop.json"), ("docs", "OPERATIONS.md")):
            with self.subTest(path=parts):
                target = self.tmp.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f'{{"path": "{NIX_HOME}/x"}}\n', encoding="utf-8")
                self.assertEqual(1, len(prose_lint.check_file(target, {"home-path"}, self.tmp)))

    def compose(self, entry: str) -> str:
        """A constructed Compose file whose one service mounts `entry`, the line under test."""
        return f"services:\n  ledger:\n    image: example/ledger\n    volumes:\n{entry}\n"

    def test_a_compose_container_path_is_not_a_home(self) -> None:
        """A mount's container side is a path the image ships, so it names no account on a host.

        The account is the same constructed name every other case flags, so only the side of the
        mapping it sits on decides the verdict.
        """
        for entry in (
            f"      - ${{LEDGER_DATA:?LEDGER_DATA is required}}/config:{NIX_HOME}/media",
            f'      - "./config:{NIX_HOME}/media:ro"',
            f"      - ledger-cache:{NIX_HOME}/.cache",
            f"    - ./config:{NIX_HOME}/media",
            f"      - type: bind\n        source: ./config\n        target: {NIX_HOME}/media",
        ):
            for name in ("compose.yml", "docker-compose.yaml", "compose.override.yml"):
                with self.subTest(entry=entry, name=name):
                    self.assertEqual([], self.kinds(self.compose(entry), {"home-path"}, name))

    def test_a_compose_host_path_is_still_a_home(self) -> None:
        """The host side of the same mapping, and the same text read anywhere else, still report."""
        for entry, name in (
            (f"      - {NIX_HOME}/config:/srv/media", "compose.yml"),
            (f"      - ${{LEDGER_DATA:-{NIX_HOME}}}/config:/srv/media", "compose.yml"),
            (f"      - C:/Users/{BAIT_USER}/config:/srv/media", "compose.yml"),
            (f"      - type: bind\n        source: {NIX_HOME}/config", "compose.yml"),
            (f"      - ./config:{NIX_HOME}/media", "ledger.yml"),
            (f"    environment:\n      - SEARCH=/srv:{NIX_HOME}/bin", "compose.yml"),
            (f"      - ./config:/srv/media\nx-paths:\n- /srv:{NIX_HOME}/bin", "compose.yml"),
        ):
            with self.subTest(entry=entry, name=name):
                self.assertEqual(
                    ["home-path"], self.kinds(self.compose(entry), {"home-path"}, name)
                )

    def test_a_compose_block_scalar_is_text_rather_than_a_volume(self) -> None:
        """A `volumes:` key or a mount inside a `|` or `>` scalar is text, so the rule reads it.

        The real volume entry after each scalar still names a container path, so exactly one
        finding means the scalar ended where its indentation returned.
        """
        real = f"    volumes:\n      - ledger-cache:{NIX_HOME}/data\n"
        for indicator in ("|", ">", "|-", ">+", "|2", "|-2", "&note |", "!!str >", "| # note"):
            text = (
                f"services:\n  ledger:\n    x-readme: {indicator}\n      volumes:\n"
                f"        - ledger-cache:{NIX_HOME}/data\n{real}"
            )
            with self.subTest(indicator=indicator):
                self.assertEqual(["home-path"], self.kinds(text, {"home-path"}, "compose.yml"))
        for key, indicator in (
            ("x-a#b", "|"),
            ("x-a#b", "| # note"),
            ("x-a#b", ">-"),
            ('"x-a#b"', "|"),
            ("'x a'", "|"),
            ('"x #b"', "|"),
            ("'x # b'", "|"),
            ("x", "| # note"),
        ):
            text = (
                f"services:\n  ledger:\n    {key}: {indicator}\n      volumes:\n"
                f"        - ledger-cache:{NIX_HOME}/data\n{real}"
            )
            with self.subTest(key=key, indicator=indicator):
                self.assertEqual(["home-path"], self.kinds(text, {"home-path"}, "compose.yml"))
        target = f"        target: {NIX_HOME}/media"
        for entry in (
            f"      - type: bind\n        x-note: |\n          - ./old:{NIX_HOME}/media\n{target}",
            f"      - x-note: >-\n          - ./old:{NIX_HOME}/media\n{target}",
            f"      - |\n        - ./old:{NIX_HOME}/media\n      - ./config:{NIX_HOME}/media",
        ):
            with self.subTest(entry=entry):
                self.assertEqual(
                    ["home-path"], self.kinds(self.compose(entry), {"home-path"}, "compose.yml")
                )


class TestTocRule(unittest.TestCase):
    """The `toc` rule, which judges a whole Markdown file even under a diff."""

    STALE = (
        "# T <!-- omit from toc -->\n\n## Table of Contents <!-- omit from toc -->\n\n"
        "- [Old](#old)\n\n## A\n\nA changed line.\n"
    )

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, name: str, text: str) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_run_naming_no_rule_reports_a_stale_list(self) -> None:
        """A rule outside DEFAULT_RULES reads as enforced while nothing runs it."""
        self.assertIn("toc", prose_lint.DEFAULT_RULES)
        self.write("DOC.md", self.STALE)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(1, prose_lint.main([str(self.tmp)]))
        self.assertIn("DOC.md:3: toc: ", out.getvalue())

    def test_a_stale_list_is_flagged_on_the_heading(self) -> None:
        found = prose_lint.check_file(self.write("DOC.md", self.STALE), {"toc"}, self.tmp)
        self.assertEqual(
            [
                (
                    3,
                    "toc",
                    "Stale TOC, run scripts/toc_lint.py --fix FILE, downstream via hub_fetch_run.py",
                )
            ],
            found,
        )

    def test_a_current_list_and_a_non_markdown_file_are_clean(self) -> None:
        fixed = self.STALE.replace("- [Old](#old)", "- [A](#a)")
        self.assertEqual([], prose_lint.check_file(self.write("DOC.md", fixed), {"toc"}, self.tmp))
        self.assertEqual(
            [], prose_lint.check_file(self.write("x.txt", self.STALE), {"toc"}, self.tmp)
        )

    def test_the_root_readme_must_carry_a_list(self) -> None:
        found = prose_lint.check_file(self.write("README.md", "# T\n"), {"toc"}, self.tmp)
        self.assertEqual(["toc"], [kind for _, kind, _ in found])

    def test_a_diff_reports_a_finding_on_a_line_it_did_not_change(self) -> None:
        """The stale list sits on line 3 and the diff touches line 9 only."""
        path = self.write("DOC.md", self.STALE)
        with (
            mock.patch.object(prose_lint, "discover", return_value=[path]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"DOC.md": {9}}),
        ):
            self.assertEqual(
                1, prose_lint.main(["--check", "toc", "--diff", "HEAD", str(self.tmp)])
            )


class TestTocListExemption(BaitCase):
    """A TOC line is skipped only where it is exactly the entry `markdown_toc` generates."""

    RULES: ClassVar[set[str]] = {"dash", "spelling", "sentence-length", "dupword", "charset"}
    ENTRY = "- [Colour - the the tone](#colour---the-the-tone)"
    HEAD = "## Colour - the the tone"

    def doc(self, entry: str, heading: str = "Table of Contents") -> str:
        return f"# T <!-- omit from toc -->\n\n## {heading}\n\n{entry}\n\n{self.HEAD}\n\nText.\n"

    def lines(self, text: str | bytes, rules: set[str] | None = None) -> set[int]:
        """The lines the gate flags in `text`, written as bytes so no line ending changes."""
        path = self.tmp / "bait.md"
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        found = prose_lint.check_file(path, rules or self.RULES)
        return {n for n, _kind, _msg in found}

    def test_the_exact_generated_entry_is_not_read(self) -> None:
        self.assertEqual({7}, self.lines(self.doc(self.ENTRY)))

    def test_the_listed_heading_is_still_flagged_on_its_own_line(self) -> None:
        path = self.tmp / "bait.md"
        path.write_text(self.doc(self.ENTRY), encoding="utf-8")
        kinds = sorted(k for n, k, _m in prose_lint.check_file(path, self.RULES) if n == 7)
        self.assertEqual(["dash", "dupword", "spelling"], kinds)

    def test_a_stale_or_hand_edited_entry_is_still_read(self) -> None:
        stale = self.ENTRY.replace("tone", "tune")
        self.assertEqual({5, 7}, self.lines(self.doc(stale)))
        edited = self.ENTRY.replace("#colour---the-the-tone", "#colour")
        self.assertEqual({5, 7}, self.lines(self.doc(edited)))

    def test_the_anchor_list_shape_outside_a_toc_section_is_flagged(self) -> None:
        self.assertEqual({5, 7}, self.lines(self.doc(self.ENTRY, "Links")))

    def test_a_fenced_toc_heading_exempts_nothing(self) -> None:
        text = f"```md\n## Table of Contents\n```\n\n{self.ENTRY}\n\n{self.HEAD}\n"
        self.assertEqual({5, 7}, self.lines(text))

    def test_a_missing_sibling_exempts_nothing(self) -> None:
        with mock.patch.object(prose_lint, "toc_module", side_effect=ImportError("markdown_toc")):
            self.assertEqual({5, 7}, self.lines(self.doc(self.ENTRY)))

    def test_the_toc_rule_still_reads_the_entry(self) -> None:
        """The exemption runs only beside another rule, so `toc` is selected with the others.

        The exempt line is gone from the other rules' findings, and a current list is not reported
        stale, so the `toc` rule still read it. A stale list is reported on its heading.
        """
        rules = self.RULES | {"toc"}
        text = (
            "# T <!-- omit from toc -->\n\n## Table of Contents <!-- omit from toc -->\n\n"
            f"{self.ENTRY}\n\n{self.HEAD}\n"
        )
        self.assertEqual({7}, self.lines(text, rules))
        self.assertIn("toc", self.kinds(text.replace("tone)", "tune)"), rules))

    def test_a_nested_entry_is_not_read(self) -> None:
        entries = f"{self.ENTRY}\n  - [Colour - the the hue](#colour---the-the-hue)"
        text = self.doc(entries) + "\n### Colour - the the hue\n"
        self.assertEqual({8, 12}, self.lines(text))

    def test_a_crlf_file_exempts_the_same_line(self) -> None:
        self.assertEqual({7}, self.lines(self.doc(self.ENTRY).replace("\n", "\r\n")))

    def test_a_byte_order_mark_exempts_the_same_line(self) -> None:
        self.assertEqual({7}, self.lines(b"\xef\xbb\xbf" + self.doc(self.ENTRY).encode()))

    def test_front_matter_shifts_the_exempt_line_with_it(self) -> None:
        self.assertEqual({11}, self.lines(f"---\ntitle: T\n---\n\n{self.doc(self.ENTRY)}"))

    def test_each_entry_of_a_loose_list_is_not_read(self) -> None:
        entries = f"{self.ENTRY}\n\n- [Colour - the the hue](#colour---the-the-hue)"
        text = self.doc(entries) + "\n## Colour - the the hue\n"
        self.assertEqual({9, 13}, self.lines(text))

    def test_a_second_anchor_list_under_the_heading_is_read(self) -> None:
        """Only the first list is the generated one, so a later list is read whatever it holds."""
        text = self.doc(f"{self.ENTRY}\n\nAlso.\n\n{self.ENTRY}")
        self.assertEqual({9, 11}, self.lines(text))

    def test_an_exempt_line_under_a_diff_is_not_reported(self) -> None:
        path = self.tmp / "DOC.md"
        path.write_text(self.doc(self.ENTRY), encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "discover", return_value=[path]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"DOC.md": {5}}),
        ):
            self.assertEqual(
                0, prose_lint.main(["--check", "dash", "--diff", "HEAD", str(self.tmp)])
            )


class TestDeadPathRule(unittest.TestCase):
    """The `dead-path` rule on Markdown prose units."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def git(self, root: Path, *args: str) -> None:
        # Signing is disabled explicitly, since a host that signs by default cannot commit here.
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.email=gate@example.invalid",
                "-c",
                "user.name=gate test",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    def repo(self) -> Path:
        """A repository that tracked `scripts/gone.py` once and then deleted it."""
        root = self.tmp / "repo"
        (root / "scripts").mkdir(parents=True)
        (root / "scripts" / "gone.py").write_text("print()\n", encoding="utf-8")
        (root / "scripts" / "kept.py").write_text("print()\n", encoding="utf-8")
        self.git(root, "init", "-q")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "base")
        self.git(root, "rm", "-q", "scripts/gone.py")
        self.git(root, "commit", "-qm", "delete")
        return root

    def kinds(self, root: Path, text: str, rel: str = "DOC.md") -> list[str]:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return [kind for _, kind, _ in prose_lint.check_file(path, {"dead-path"}, root)]

    def test_a_deleted_path_in_a_span_is_flagged(self) -> None:
        root = self.repo()
        self.assertIn("dead-path", self.kinds(root, "Run `scripts/gone.py` to apply.\n"))

    def test_a_link_between_two_cells_backticks_is_still_read(self) -> None:
        """markdown-it-py ends a cell inside a code span, so the backticks pair across no cell."""
        root = self.repo()
        table = "| A | B | C |\n| --- | --- | --- |\n| x `a | [d](scripts/gone.py) | b` |\n"
        self.assertIn("dead-path", self.kinds(root, table))

    def test_a_lone_backtick_in_an_earlier_cell_hides_no_later_span(self) -> None:
        root = self.repo()
        table = "| A | B |\n| --- | --- |\n| 2` x | `scripts/gone.py` |\n"
        self.assertIn("dead-path", self.kinds(root, table))

    def test_a_living_path_is_not_a_finding(self) -> None:
        root = self.repo()
        self.assertEqual([], self.kinds(root, "Run `scripts/kept.py` to apply.\n"))

    def test_a_span_wrapped_across_a_line_hides_no_later_link(self) -> None:
        """Paired a line at a time, its closer pairs with the next span's opener over the link."""
        root = self.repo()
        text = "Run the `long\nspan` and [the script](scripts/gone.py) and `x`.\n"
        self.assertEqual(["dead-path"], self.kinds(root, text))

    def test_a_span_after_a_wrapped_one_is_read(self) -> None:
        root = self.repo()
        text = "A wrapped `opener\nthen` and `scripts/gone.py` too.\n"
        self.assertEqual(["dead-path"], self.kinds(root, text))

    def test_an_escaped_backtick_hides_no_later_span(self) -> None:
        root = self.repo()
        text = "An escaped \\` tick and `scripts/gone.py` here.\n"
        self.assertEqual(["dead-path"], self.kinds(root, text))

    def test_a_link_inside_a_wrapped_span_is_code_rather_than_a_link(self) -> None:
        root = self.repo()
        text = "A `span [x](scripts/gone.py)\nwraps` here.\n"
        self.assertEqual([], self.kinds(root, text))

    def test_a_path_with_no_history_here_is_not_a_finding(self) -> None:
        """A proposal in a backlog and another repository's layout both name unborn paths."""
        root = self.repo()
        self.assertEqual([], self.kinds(root, "Ship `scripts/future.py` next.\n"))

    def test_a_reference_definition_to_a_deleted_target_is_flagged(self) -> None:
        root = self.repo()
        self.assertIn("dead-path", self.kinds(root, "[gone]: ./scripts/gone.py\n"))
        self.assertEqual([], self.kinds(root, "[kept]: ./scripts/kept.py\n"))

    def test_an_inline_link_to_a_deleted_target_is_flagged(self) -> None:
        root = self.repo()
        self.assertIn("dead-path", self.kinds(root, "See [the script](scripts/gone.py).\n"))

    def test_a_relative_mention_anchors_on_the_files_own_directory(self) -> None:
        root = self.repo()
        self.assertIn(
            "dead-path", self.kinds(root, "See [it](../scripts/gone.py).\n", rel="docs/D.md")
        )
        self.assertEqual([], self.kinds(root, "See [it](../scripts/kept.py).\n", rel="docs/D.md"))

    def test_an_uppercase_markdown_suffix_is_judged_for_dead_paths(self) -> None:
        root = self.repo()
        self.assertIn(
            "dead-path", self.kinds(root, "Run `scripts/gone.py` to apply.\n", rel="DOC.MD")
        )

    def test_a_ref_or_directory_shaped_span_is_not_a_candidate(self) -> None:
        """`origin/develop` styles a ref and `scripts/` a layout, and neither asserts a file."""
        root = self.repo()
        for text in (
            "Fetched from `origin/develop` here.\n",
            "The `scripts/` tree holds the tools.\n",
            "A run like `./scripts/...` is elided.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(root, text))

    def test_a_fenced_block_is_skipped(self) -> None:
        """A fence quotes a transcript or an example, which may legitimately show any path."""
        root = self.repo()
        self.assertEqual([], self.kinds(root, "```sh\npython3 scripts/gone.py\n```\n"))

    def test_a_manifest_declared_carried_path_is_exempt(self) -> None:
        """The hub's instance of a carried file retires to a snippet, and docs still name it."""
        root = self.repo()
        (root / "spec").mkdir()
        (root / "spec" / "files.json").write_text(
            json.dumps({"baseline": [{"path": "scripts/gone.py"}]}), encoding="utf-8"
        )
        prose_lint.carried_paths.cache_clear()
        self.addCleanup(prose_lint.carried_paths.cache_clear)
        self.assertEqual([], self.kinds(root, "Run `scripts/gone.py` to apply.\n"))

    def test_a_hub_hosted_path_is_exempt(self) -> None:
        """A repo that retired its copy still names the hub's, which is the pointer the rule wants.

        The manifest exemption cannot reach this one, since no repository carries `spec/files.json`,
        so without the literal set every retirement fails its own promotion gate.
        """
        root = self.tmp / "retired"
        (root / "repo-config").mkdir(parents=True)
        (root / "repo-config" / "configure.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        self.git(root, "init", "-q")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "base")
        self.git(root, "rm", "-q", "repo-config/configure.sh")
        self.git(root, "commit", "-qm", "retire")
        self.assertEqual([], self.kinds(root, "Run the hub's `repo-config/configure.sh`.\n"))

    def test_the_hub_hosted_set_matches_the_ledger(self) -> None:
        """The data file's list is a copy of the ledger, so a retirement missing it fails here."""
        ledger: dict[str, Any] = json.loads(
            (REPO / "spec" / "divergences.json").read_text(encoding="utf-8")
        )
        data = (PROSE_LINT_SCRIPT.parent / "prose-gate.json").read_text(encoding="utf-8")
        retired = {
            e["path"]
            for group in ("dispositions", "gaps")
            for e in ledger.get(group, [])
            if isinstance(e, dict) and e.get("disposition") == "retire"
        }
        self.assertEqual(retired, set(json.loads(data)["exemptions"]["hub_hosted"]))

    def test_without_git_the_rule_stands_down(self) -> None:
        """No history means no deletion signature, so nothing is reported rather than guessed."""
        bare = self.tmp / "bare"
        bare.mkdir()
        path = bare / "DOC.md"
        path.write_text("Run `scripts/gone.py` to apply.\n", encoding="utf-8")
        self.assertEqual([], [k for _, k, _ in prose_lint.check_file(path, {"dead-path"})])

    def test_a_shallow_clone_stands_down_loudly(self) -> None:
        """A shallow clone holds no deletion history, so a run there says so and reports nothing.

        Without the announcement a shallow CI checkout would pass every mention forever, which
        is the silent-stop failure the sweep floor exists to prevent.
        """
        root = self.repo()
        (root / "DOC.md").write_text("Run `scripts/gone.py` to apply.\n", encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "doc")
        shallow = self.tmp / "shallow"
        subprocess.run(
            ["git", "clone", "-q", "--depth", "1", f"file://{root}", str(shallow)],
            check=True,
            capture_output=True,
        )
        err = io.StringIO()
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
            contextlib.chdir(shallow),
        ):
            rc = prose_lint.main([".", "--check", "dead-path"])
        self.assertEqual(0, rc)
        self.assertIn("shallow", err.getvalue())

    def test_this_repository_is_clean_of_dead_paths(self) -> None:
        """The gate ships clean on its own tree, so every finding after this is a regression."""
        md = [
            p
            for p in REPO.rglob("*.md")
            if not prose_lint.GENERATED_ROOTS.intersection(p.relative_to(REPO).parts)
            and "reports" not in p.relative_to(REPO).parts
        ]
        hits = [
            (prose_lint.rel(p), ln, msg)
            for p in md
            for ln, kind, msg in prose_lint.check_file(p, {"dead-path"}, REPO)
            if kind == "dead-path"
        ]
        self.assertEqual([], hits)


class TestIssueRefRule(unittest.TestCase):
    """The `issue-ref` rule on instruction text, comments, and docstrings."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def kinds(self, name: str, text: str) -> list[str]:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return [kind for _, kind, _ in prose_lint.check_file(path, {"issue-ref"}, self.tmp)]

    def test_a_comment_carries_the_finding_in_every_syntax(self) -> None:
        for name, text in (
            ("a.py", "# The retry is one character in (#1011).\nx = 1\n"),
            ("a.sh", "# The retry is one character in (#1011).\nx=1\n"),
            ("a.yml", "# The retry is one character in (#1011).\nx: 1\n"),
            ("a.ps1", "# The retry is one character in (#1011).\n$x = 1\n"),
        ):
            with self.subTest(name=name):
                self.assertEqual(["issue-ref"], self.kinds(name, text))

    def test_a_trailing_line_comment_is_out_of_scope(self) -> None:
        """The same bound `comment-added` carries, and for the same reason it carries it."""
        self.assertEqual([], self.kinds("a.py", "x = 1  # per #1011\n"))

    def test_a_wrapped_block_comment_is_read_from_its_second_line(self) -> None:
        """A continuation line opens its own line, so the leading test reads it as one.

        The extractor reports a non-empty continuation line of an open block as leading, whatever
        preceded the opener. That is because such a line carries no marker of its own to judge. The
        finding is wanted, the comment being a real one carrying a real reference.
        """
        self.assertEqual([], self.kinds("a.c", "int y = 2; /* see #1234 for why */\n"))
        self.assertEqual(
            ["issue-ref"], self.kinds("b.c", "int x = 1; /* see\n   #1234 for why */\n")
        )

    def test_a_block_opener_that_swallows_the_reference_hash_is_read(self) -> None:
        """PowerShell's `<#` is the one opener in the syntax table ending in the marker character.

        The body loses that `#` with the opener, so only the comment as written carries it. Only a
        block comment bounded by its closer can be read that way without taking in code.
        """
        self.assertEqual(["issue-ref"], self.kinds("a.ps1", "<#1011 was the cause. #>\n"))
        self.assertEqual([], self.kinds("b.ps1", '<# Doc. #> $x = "#1011"\n'))

    def test_a_docstring_carries_it_and_reports_its_own_line(self) -> None:
        text = '"""Module.\n\nThe walk was O(N^2) once (#1011).\n"""\n\n\ndef f() -> None:\n    """Body (#973)."""\n'
        path = self.tmp / "a.py"
        path.write_text(text, encoding="utf-8")
        found = prose_lint.check_file(path, {"issue-ref"}, self.tmp)
        self.assertEqual([3, 8], [line for line, _, _ in found])

    def test_a_string_literal_is_left_alone(self) -> None:
        """A test builds the numbers it asserts against, so reading one reports a fixture."""
        self.assertEqual([], self.kinds("a.py", 'assert "#11 already succeeds #10" in err\n'))

    def test_a_reference_hugging_a_leading_comment_marker_is_read(self) -> None:
        """The body has the marker off, so the reference's own `#` is gone with it.

        The comment is read as written as well. That is what tells `#N was the cause` from the
        `# N items` the same body spells once the marker and the space are stripped. Only where the
        marker opens the line, since mid-line the scan's own marker is a guess.
        """
        for name, text in (
            ("a.py", "#1011 was the cause.\nx = 1\n"),
            ("a.sh", "#1011 was the cause.\nx=1\n"),
            ("a.yml", "#1011 was the cause.\nkey: 1\n"),
        ):
            with self.subTest(name=name):
                self.assertEqual(["issue-ref"], self.kinds(name, text))
        self.assertEqual([], self.kinds("c.py", "# 1011 items were read.\nx = 1\n"))

    def test_a_marker_the_language_does_not_read_as_one_reports_nothing(self) -> None:
        """Only a marker that opens the line is read as written, since mid-line it is a guess.

        The parser takes the first `#` on a line whatever the language does with it. So the written
        spelling of each of these carries a `#` the body does not:

        - a URI fragment in a YAML value
        - a shell parameter expansion
        - a trailing comment

        A leading marker is a comment in every language the gate knows, and that is the position
        this reads.
        """
        for name, text in (
            ("a.yml", "docs: https://example.invalid/spec#4217\n"),
            ("a.yml", "other: a#1011\n"),
            ("a.sh", "curl https://example.invalid/spec#4217 -o f\n"),
            ("b.sh", "n=${#12}\n"),
            ("a.toml", 'docs = "https://example.invalid/spec#4217"\n'),
            ("b.py", "x = 1  #1011 caused it\n"),
            ("c.yml", "other: some#thing#1011\n"),
            ("d.yml", "run: sed -i 's#build#1011#g' f\n"),
            (".gitattributes", "* text=auto eol=lf#a#1011\n"),
            ("c.sh", "echo a#b#1011\n"),
        ):
            with self.subTest(name=name, text=text):
                self.assertEqual([], self.kinds(name, text))

    def test_a_non_ascii_docstring_line_does_not_shift_the_span(self) -> None:
        """A column counted in UTF-8 bytes rather than characters mis-cuts the span.

        Over-running pulls the code beside the closing quote in, which reports a string literal.
        Under-running cuts the opening of the text, which drops the reference this rule is for.
        """
        wide = "\u00b5" * 10
        self.assertEqual([], self.kinds("a.py", f'def f():\n    """{wide}"""; y = "#2022"\n'))
        self.assertEqual(
            ["issue-ref"], self.kinds("b.py", 'def f(x="\u00b5\u00b5\u00b5\u00b5"): """#1011."""\n')
        )

    def test_a_uri_fragment_is_not_a_reference(self) -> None:
        """A fragment is a number after a `#` and names a heading rather than an issue."""
        self.assertEqual(
            [], self.kinds("a.py", "# See https://example.invalid/spec#4217 here.\nx = 1\n")
        )
        self.assertEqual([], self.kinds("AGENTS.md", "See <https://example.invalid/spec#4217>.\n"))

    def test_a_reference_definition_label_is_read(self) -> None:
        """Only the destination is blanked, and a label renders as prose the reader sees."""
        self.assertEqual(["issue-ref"], self.kinds("RESYNC.md", "[#1011]: #1011\n"))

    def test_a_file_that_will_not_parse_is_still_read(self) -> None:
        """The lexer never refuses a file, so a half-written one is read rather than skipped."""
        self.assertEqual(["issue-ref"], self.kinds("a.py", "def f(:\n    # per #1011\n"))

    def test_instruction_text_is_read_whole(self) -> None:
        for name in (
            "GOVERNANCE.md",
            "AGENTS.md",
            "OPERATIONS.md",
            ".github/copilot-instructions.md",
            ".agents/skills/x/SKILL.md",
            ".github/skills/x/SKILL.md",
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    ["issue-ref"], self.kinds(name, "The rule was settled in #1011.\n")
                )

    def test_the_repository_own_narrative_keeps_its_references(self) -> None:
        """A tracker and a history exist to carry exactly these, and a README is not rule text."""
        for name in ("README.md", "TODO.md", "HISTORY.md", "docs/rollout.md", "scripts/README.md"):
            with self.subTest(name=name):
                self.assertEqual([], self.kinds(name, "Shipped in #1011.\n"))
        # A README under a Skills root is rule text by its root, which the rule says in so many words.
        self.assertEqual(
            ["issue-ref"], self.kinds(".agents/skills/README.md", "Shipped in #1011.\n")
        )

    def test_a_fenced_example_in_instruction_text_is_not_read(self) -> None:
        """A fence is quoted content rather than the document's own prose, as every rule reads it.

        An inline code span is not exempt, and deliberately so. That is because backticks around a
        reference are how one is ordinarily written rather than a signal that it is being quoted.
        """
        self.assertEqual([], self.kinds("GOVERNANCE.md", "Text.\n\n```text\nFixes #1011\n```\n"))
        self.assertEqual(
            ["issue-ref"], self.kinds("AGENTS.md", "A commit message reads `Fixes #1011`.\n")
        )

    def test_the_cross_repository_spelling_is_caught(self) -> None:
        self.assertEqual(
            ["issue-ref"], self.kinds("a.py", "# Settled in owner/repo#1011.\nx = 1\n")
        )

    def test_the_placeholder_the_rule_text_uses_escapes_its_own_gate(self) -> None:
        """`#N` is the fleet placeholder, so a rule showing the form it bans stays clean."""
        self.assertEqual([], self.kinds("GOVERNANCE.md", "Render it as `[#N](url/pull/N)`.\n"))

    def test_a_shape_that_is_not_a_reference_is_not_matched(self) -> None:
        for body in ("#1a2b3c", "# 1011", "ISO 1011", "#123456"):
            with self.subTest(body=body):
                self.assertEqual([], self.kinds("a.py", f"# Reads {body} here.\nx = 1\n"))

    def test_the_digit_bounds_are_choices_rather_than_facts_about_a_reference(self) -> None:
        """Both bounds let a real reference through, which the rule text covers and this does not.

        One digit is the shape of an ordinal and of an enumeration, and six is the shape of a hex
        color. So each bound trades a detection for the false positives the other side carries.
        """
        for body in ("#5", "#123456"):
            with self.subTest(body=body):
                self.assertEqual([], self.kinds("a.py", f"# Settled in {body}.\nx = 1\n"))
        self.assertEqual(["issue-ref"], self.kinds("b.py", "# Settled in #12.\nx = 1\n"))
        self.assertEqual(["issue-ref"], self.kinds("c.py", "# Settled in #12345.\nx = 1\n"))

    def test_a_documentation_comment_is_read_like_any_other(self) -> None:
        """`comment-added` skips one and this rule must not, or C# escapes what PowerShell carries.

        C# is the case that carries the widening. PowerShell declares its help block for
        `comment-added` alone, so no other rule skips one.
        """
        self.assertEqual(
            ["issue-ref"], self.kinds("a.cs", "/// <summary>See #1011</summary>\nint x = 1;\n")
        )

    def test_a_statement_sharing_the_closing_quote_line_is_not_read(self) -> None:
        """The docstring span is sliced at its own columns, so the string beside it stays code."""
        self.assertEqual([], self.kinds("a.py", 'def f() -> None:\n    """Doc."""; y = "#1011"\n'))

    def test_one_reference_on_one_line_reports_once(self) -> None:
        """The line is the unit, so one reference on it is one finding however many reads see it.

        A docstring line carrying a comment is read twice over, and a comment is read twice again,
        as written and with its marker off. Two distinct comments on one line collapse the same
        way, which is what `comment-added` already does for the same reason.
        """
        self.assertEqual(
            ["issue-ref"],
            self.kinds("a.py", 'def f() -> None:\n    """Body #1011."""  # per #1011\n'),
        )

    def test_an_anchor_to_a_heading_is_not_a_reference(self) -> None:
        """A heading that opens on a number anchors to a link destination carrying the same shape.

        The blanking that hides it is also what hid every URL spelling of a real reference. The
        forge pattern reads those off the unblanked line instead. A destination naming no tracker is
        untouched by that pattern. So both halves hold at once: the anchor passes and the link text
        beside it still reports.
        """
        self.assertEqual([], self.kinds("AUDIT.md", "[section 10](#10-converge-apply-the-fixes)\n"))
        self.assertEqual([], self.kinds("AGENTS.md", "[s]: #10-converge\n"))
        self.assertEqual(
            ["issue-ref"],
            self.kinds("GOVERNANCE.md", "See [#1011](https://x.invalid/pull/1011).\n"),
        )

    def test_one_reference_on_one_line_is_one_finding_in_either_spelling(self) -> None:
        """The line is the unit, and a link carries the same reference twice over.

        The destination names it and the link text spells it bare, so a key on the matched text
        reports one reference as two. The number both patterns capture is the key instead.
        """
        url = "https://github.com/acme/widget/issues/4242"
        self.assertEqual(["issue-ref"], self.kinds("CODESTYLE.md", f"See [#4242]({url}) today.\n"))
        self.assertEqual(
            ["issue-ref", "issue-ref"],
            self.kinds("CODESTYLE.md", f"See [#4243]({url}) today.\n"),
        )

    def test_a_service_subdomain_is_not_the_forge_host(self) -> None:
        """The tracker is served from the bare host, so a service beside it is a different service.

        `www` is that host's own alias rather than a service of its own. That is why it reads as the
        host and the two constructed service names below do not.
        """
        for url in (
            "https://docs.github.com/acme/widget/issues/4242",
            "https://raw.github.com/acme/widget/issues/4242",
        ):
            with self.subTest(url=url):
                self.assertEqual([], self.kinds("CODESTYLE.md", f"See {url} today.\n"))
        self.assertEqual(
            ["issue-ref"],
            self.kinds("CODESTYLE.md", "See https://www.github.com/acme/widget/pull/4242 now.\n"),
        )

    def test_two_references_sharing_a_number_on_one_line_report_once(self) -> None:
        """The digit key's own cost, pinned so a later change meets it rather than finds it.

        Two projects number their trackers independently, so one line can name two references under
        one number and the key cannot tell them apart. The second reports on the run after the first
        is fixed. That is a round rather than a lost detection, and it is written down either way.
        """
        text = (
            "See https://github.com/acme/widget/issues/4242 and "
            "https://github.com/other/thing/issues/4242 now.\n"
        )
        self.assertEqual(["issue-ref"], self.kinds("CODESTYLE.md", text))

    def test_only_the_skill_roots_are_instruction_text(self) -> None:
        """A product with a `skills/` directory of its own is not carrying fleet law in it."""
        for name in ("src/skills/notes.md", "docs/skills/guide.md", "skills/top.md"):
            with self.subTest(name=name):
                self.assertEqual([], self.kinds(name, "Shipped in #1011.\n"))
        self.assertEqual(
            ["issue-ref"],
            self.kinds(".claude-plugin/fleet-skills/skills/x/SKILL.md", "Shipped in #1011.\n"),
        )

    def test_the_link_spelling_is_read_in_instruction_text(self) -> None:
        """Every link form of one reference, each of which passed while the bare form reported."""
        url = "https://github.com/acme/widget/pull/4242"
        for label, text in (
            ("inline", f"The [pull request]({url}) landed.\n"),
            ("bare", f"See {url} for the history.\n"),
            ("definition", f"The [pull request][pr-a] landed.\n\n[pr-a]: {url}\n"),
            ("issues", "See https://github.com/acme/widget/issues/4242 today.\n"),
        ):
            with self.subTest(form=label):
                self.assertEqual(["issue-ref"], self.kinds("CODESTYLE.md", text))

    def test_a_link_naming_another_tracker_is_kept_in_code(self) -> None:
        """The surface split the rule turns on: in code the link is the citation for the line."""
        text = (
            "# Raise the frequency to clear the timeout.\n"
            "# https://github.com/acme/widget/issues/4242\n"
            "frequency: 400kHz\n"
        )
        self.assertEqual([], self.kinds("a.yml", text))

    def test_a_link_in_a_narrative_document_is_kept(self) -> None:
        """A tracker, a history and a README exist to carry exactly these references."""
        text = "Landed in https://github.com/acme/widget/pull/4242 upstream.\n"
        for name in ("README.md", "HISTORY.md", "TODO.md"):
            with self.subTest(name=name):
                self.assertEqual([], self.kinds(name, text))

    def test_a_fenced_link_is_quoted_rather_than_stated(self) -> None:
        """The same bound the bare form already carries, a fence quoting content."""
        text = "Text.\n\n```\nhttps://github.com/acme/widget/pull/4242\n```\n"
        self.assertEqual([], self.kinds("CODESTYLE.md", text))

    def test_a_link_to_something_other_than_a_tracker_is_not_a_reference(self) -> None:
        """The path decides it, so a link to a file, a release or a repository is untouched."""
        for url in (
            "https://github.com/acme/widget",
            "https://github.com/acme/widget/blob/main/README.md",
            "https://github.com/acme/widget/releases/tag/4242",
            "https://example.com/acme/widget/pull/4242",
        ):
            with self.subTest(url=url):
                self.assertEqual([], self.kinds("CODESTYLE.md", f"See {url} today.\n"))

    def test_the_rule_gates_a_pull_request_rather_than_waiting_to_be_named(self) -> None:
        self.assertIn("issue-ref", prose_lint.RULES)
        self.assertIn("issue-ref", prose_lint.DEFAULT_RULES)

    def test_the_skill_states_the_rule_this_gate_reads(self) -> None:
        """The gate reads one half of the ban, so the rule text has to carry the other."""
        doc = COMMENT_AND_DOC_STYLE_SKILL.read_text(encoding="utf-8")
        section = re.search(
            r"^## Issue, pull request, and commit references$(.*?)^## ",
            doc,
            re.MULTILINE | re.DOTALL,
        )
        if section is None:
            self.fail("the reference-ban heading moved, so the parse is blind")
        body = section.group(1)
        self.assertIn("issue-ref", body)
        self.assertIn("docstring", body)
        # The enumeration is read out of the opening paragraph and compared both ways.
        # Asserting only that each name appears somewhere in the section was satisfiable elsewhere.
        # A name the surfaces sentence had dropped passed on the carve-out paragraph mentioning it.
        opening = body.strip().split("\n\n")[0]
        named: set[str] = set(re.findall(r"`([^`]+\.md)`", opening))
        self.assertEqual(set(prose_lint.INSTRUCTION_DOCS), named)


class TestPasteSafeRule(BaitCase):
    """The `paste-safe` rule on a Markdown command a reader copies and runs."""

    def hits(self, text: str) -> list[tuple[int, str]]:
        path = self.tmp / "bait.md"
        path.write_text(text, encoding="utf-8")
        return [(n, message) for n, _, message in prose_lint.check_file(path, {"paste-safe"})]

    def lines(self, text: str) -> list[int]:
        return [n for n, _ in self.hits(text)]

    def test_each_shape_in_a_command_span_is_a_finding(self) -> None:
        for span, token in (
            ("gh pr view <number>", "<number>"),
            ("spec/audit.py [RepoName]", "[RepoName]"),
            ("spec/audit.py [RepoName ...]", "[RepoName ...]"),
            (
                "repo-config/configure.sh check owner/repo release|operational",
                "release|operational",
            ),
            ("git push origin <sha>:refs/heads/<branch>", "<sha>"),
            ("prose_lint.py --diff-commit -- <staged paths>", "<staged paths>"),
            ("gh repo clone <owner/repo>", "<owner/repo>"),
            ("uvx <tool@ver>", "<tool@ver>"),
        ):
            with self.subTest(span=span):
                found = self.hits(f"Run `{span}` here.\n")
                self.assertTrue(found, span)
                self.assertIn(repr(token), found[0][1])

    def test_a_bracketed_flag_is_told_to_leave_the_command(self) -> None:
        found = self.hits("Run `gh pr view 1 [--json]` here.\n")
        self.assertEqual(1, len(found))
        self.assertIn("optional flag '[--json]'", found[0][1])
        self.assertNotIn('"<--json>"', found[0][1])

    def test_the_paste_safe_forms_pass(self) -> None:
        for span in (
            'repo-config/configure.sh check "<owner>/<repo>" release',
            "git branch -d '<exact-branch>'",
            'git -C "<worktree>" status --porcelain',
            "grep -E 'a|b' file.txt",
            "git log --oneline | head -5",
            "cat < in.txt > out.txt",
            'TASK_ORIGIN="$(git -C "<base-clone>" remote get-url origin)"',
            "echo ${list[RepoName]}",
            "test -f x && [ -n y ] && [[ -z z ]]",
            "pip install -e .[dev]",
            "git push origin main  # then open <pr>",
            "cat <in.txt >out.txt",
            "jq . <in.json 2>/dev/null",
        ):
            with self.subTest(span=span):
                self.assertEqual([], self.hits(f"Run `{span}` here.\n"))

    def test_a_span_opening_with_no_command_is_not_read(self) -> None:
        for span in (
            "Bash(git -C <worktree>:*)",
            "<owner>/<repo>",
            "~/repos/<Repo>",
            "[RepoName]",
            "test_<module>.py",
        ):
            with self.subTest(span=span):
                self.assertEqual([], self.hits(f"Name `{span}` here.\n"))

    def test_a_script_given_an_argument_opens_a_command(self) -> None:
        self.assertEqual(1, len(self.hits("Run `scripts/check.py <target>` here.\n")))

    def test_each_literal_form_is_read_by_the_scanner(self) -> None:
        """Each pass above has a twin that fails, so none passes by going unread."""
        for span in (
            'TASK_ORIGIN="$(git -C <base-clone> remote get-url origin)"',
            "echo ${list[RepoName]} [RepoName]",
            "test -f x && [ -n y ] && [[ -z <z> ]]",
            "git log 'quoted' <bare>",
        ):
            with self.subTest(span=span):
                self.assertEqual(1, len(self.hits(f"Run `{span}` here.\n")))

    def test_a_heredoc_body_is_literal_and_its_opening_line_is_code(self) -> None:
        for opener in ("<<\\EOF", "<<'EOF'", "<<EOF", "<<-EOF"):
            with self.subTest(opener=opener):
                text = f"```sh\ncat {opener} > <out>\n<body>\nEOF\n```\n"
                self.assertEqual([2], self.lines(text))

    def test_a_prompt_and_an_assignment_still_open_a_command(self) -> None:
        for span in ("$ git fetch origin <target>", "GH_PAGER= gh pr view <number>"):
            with self.subTest(span=span):
                self.assertEqual(1, len(self.hits(f"Run `{span}` here.\n")))

    def test_a_shell_fence_is_read_a_line_at_a_time(self) -> None:
        text = (
            "Intro.\n\n```sh\n"
            "# A comment naming <placeholder> is not run.\n"
            "git fetch origin develop  # nor is <this>\n"
            "cat <<'EOF' > out.txt\n"
            "<body> stays literal\n"
            "EOF\n"
            'git -C "<clone>" log\n'
            "uv run --no-project --script spec/audit.py [RepoName]\n"
            "```\n"
        )
        self.assertEqual([10], self.lines(text))

    def test_a_shell_pattern_in_a_fence_is_no_placeholder(self) -> None:
        text = (
            "```sh\n"
            'case "$1" in\n'
            "  start|stop) run ;;\n"
            "  [Yy]*) yes ;;\n"
            "  [Nn]|[Nn][Oo]) no ;;\n"
            "  [Mm]aybe) later ;;\n"
            "esac\n"
            "[[ $x =~ ^[A-Za-z]+$ ]] && echo ok\n"
            "```\n"
        )
        self.assertEqual([], self.lines(text))

    def test_a_regex_operand_is_no_placeholder_but_a_real_one_still_is(self) -> None:
        text = "```sh\n[[ $x =~ [A-Za-z] ]] && echo ok\ngit fetch origin <ref>\n```\n"
        self.assertEqual([3], self.lines(text))
        self.assertEqual([2], self.lines("```sh\n[[ $x =~ <pattern> ]] && echo ok\n```\n"))

    def test_a_glob_operand_of_a_conditional_is_no_placeholder(self) -> None:
        for op in ("==", "=", "!="):
            text = f"```sh\n[[ $answer {op} [Yy] ]] && echo ok\ngit fetch origin <ref>\n```\n"
            self.assertEqual([3], self.lines(text), op)

    def test_a_bare_alternation_is_exempt_only_in_a_regex_operand(self) -> None:
        self.assertEqual(
            [2], self.lines("```sh\n[[ $x == release|operational ]] && echo ok\n```\n")
        )
        self.assertEqual([], self.lines("```sh\n[[ $x =~ release|operational ]] && echo ok\n```\n"))

    def test_a_bracket_after_a_closed_conditional_is_still_a_placeholder(self) -> None:
        text = '```sh\n[[ -n $x ]] && [ "$a" = [expected] ]\n```\n'
        self.assertEqual([2], self.lines(text))

    def test_an_equals_tilde_outside_a_conditional_is_no_regex(self) -> None:
        self.assertEqual([2], self.lines("```sh\necho x =~ [RepoName]\n```\n"))

    def test_a_quoted_assignment_with_spaces_still_opens_a_command(self) -> None:
        for span in (
            'LABEL="two words" git fetch origin <ref>',
            "A='x y' B= git fetch <ref>",
            "LABEL=two\\ words git fetch origin <ref>",
            'VERSION="$(./scripts/version.sh <ref>)"',
        ):
            with self.subTest(span=span):
                self.assertEqual([1], self.lines(f"Run `{span}` here.\n"))

    def test_a_fence_in_another_language_is_not_read(self) -> None:
        for lang in ("text", "yaml", ""):
            with self.subTest(lang=lang):
                self.assertEqual([], self.hits(f"```{lang}\n~/repos/<Repo>\n```\n"))

    def test_a_powershell_fence_keeps_its_type_literals(self) -> None:
        text = "```powershell\n[Environment]::GetFolderPath('UserProfile')\ngit fetch origin <ref>\n```\n"
        self.assertEqual([3], self.lines(text))

    def test_a_table_cell_reads_its_escaped_pipe_as_a_pipe(self) -> None:
        text = "| Step | Command |\n| --- | --- |\n| one | `configure.sh apply o/r release\\|operational` |\n"
        found = self.hits(text)
        self.assertEqual([3], [n for n, _ in found])
        self.assertIn("'release|operational'", found[0][1])

    def test_a_wrapped_span_reports_the_line_holding_the_placeholder(self) -> None:
        self.assertEqual([2], self.lines("Run `gh pr view\n<number> --json state` now.\n"))

    def test_an_alternation_inside_a_placeholder_is_one_finding(self) -> None:
        self.assertEqual(1, len(self.hits("Run `configure.sh check o/r <release|operational>`.\n")))

    def test_a_placeholder_in_a_string_a_second_shell_runs_is_a_finding(self) -> None:
        """The first shell takes the string literally, and the second reads it as a command."""
        for span, token, shell in (
            ("su -l root -c 'usermod -aG sudo <account>'", "<account>", "su"),
            ("su --command='id <account>' root", "<account>", "su"),
            ("runuser -l app -c 'ls [RepoName]'", "[RepoName]", "runuser"),
            ("sudo sh -c 'echo on > <file>'", "<file>", "sh"),
            ('bash -c "ls <dir>"', "<dir>", "bash"),
            ("bash -o pipefail -ec 'deploy release|operational'", "release|operational", "bash"),
            ("ssh -p 22 '<host>' 'rm <path>'", "<path>", "ssh"),
            ("ssh '<host>' -t 'ls' '<dir>'", "<dir>", "ssh"),
            ("ssh '<host>' 'sudo sh -c \"id <account>\"'", "<account>", "sh"),
            ("su --session-command='id <account>' root", "<account>", "su"),
            ("sudo -u app bash -c 'ls <dir>'", "<dir>", "bash"),
            ("runuser -u app -- sh -c 'ls <dir>'", "<dir>", "sh"),
            ("su -c 'echo '\\''<quoted>'\\'' <dir>' root", "<dir>", "su"),
            ('bash -c "echo ${1:-a b} <dir>"', "<dir>", "bash"),
            ("ver=$(ssh '<host>' 'cat <path>')", "<path>", "ssh"),
            ("echo \"$(bash -c 'ls <dir>')\"", "<dir>", "bash"),
            ("sudo -r sysadm_r -t sysadm_t bash -c 'ls <dir>'", "<dir>", "bash"),
            ("timeout 600 bash -c 'ls <dir>'", "<dir>", "bash"),
            ("env -u LANG bash -c 'ls <dir>'", "<dir>", "bash"),
            ("xargs -n 1 sh -c 'ls <dir>'", "<dir>", "sh"),
            ("sudo -upostgres bash -c 'ls <dir>'", "<dir>", "bash"),
            ("find . | xargs --replace sh -c 'cp {} <dest>'", "<dest>", "sh"),
            ("xargs --max-lines sh -c 'ls <dir>'", "<dir>", "sh"),
            ("runuser -lc 'ls <dir>' app", "<dir>", "runuser"),
            ("ssh '<host>' sudo sh -c \"'ls <dir>'\"", "<dir>", "sh"),
            ("bash -oc pipefail 'ls <dir>'", "<dir>", "bash"),
            ("su -- root -c 'id <dir>'", "<dir>", "su"),
            ("runuser app -- -c 'ls <dir>'", "<dir>", "runuser"),
            ("$ bash -c 'ls <dir>'", "<dir>", "bash"),
        ):
            with self.subTest(span=span):
                found = self.hits(f"Run `{span}` here.\n")
                self.assertEqual(1, len(found), found)
                self.assertIn(repr(token), found[0][1])
                self.assertIn(f"the string {shell!r} hands a second shell", found[0][1])

    def test_a_placeholder_quoted_for_the_second_shell_passes(self) -> None:
        for span in (
            "su -l root -c 'usermod -aG sudo \"<account>\"'",
            'bash -c "ls \\"<dir>\\""',
            "ssh -i '<key>' '<host>'",
            "ssh -p 22 '<host>' 'ls' > '<out>'",
            "bash -c 'echo \"$1\"' _ '<arg>'",
            "bash --rcfile '<file>' -c 'ls'",
            "su -s '<shell>' -c 'id' root",
            "sudo chsh -s /bin/bash '<account>'",
            "sh -c \"run $(cat '<file>')\"",
            "timeout 600 bash -c 'for n in 1 2; do sleep \"$n\"; done'",
            "git commit -m 'run bash -c <x>'",
            "su -c 'echo '\\''<account>'\\''' root",
            "bash -c 'ls '\\''<dir>'\\'",
            "rsync -av -e ssh '<src>' '<host>:<dst>'",
            "sudo apt install -y ssh '<pkg>' '<other>'",
            "git clone https://example.com/x/ssh '<dir>' '<other>'",
            "runuser -u postgres -- psql -c 'CREATE DATABASE <name>'",
            "command -v sh -c 'ls <dir>'",
            "sudo -l sh -c 'ls <dir>'",
            "ssh '<host>' tail $(cat '<file>')",
            'ssh \'<host>\' tail "$(cat "<file>")"',
        ):
            with self.subTest(span=span):
                self.assertEqual([], self.hits(f"Run `{span}` here.\n"))

    def test_a_second_shell_string_ends_with_its_command(self) -> None:
        text = "```sh\nssh '<host>'\necho '<not run remotely>'\nbash -c \\\n  'cat <file>'\n```\n"
        self.assertEqual([5], self.lines(text))

    def test_a_second_shell_opening_a_backtick_substitution_is_read(self) -> None:
        self.assertEqual([2], self.lines("```sh\necho `bash -c 'ls <dir>'`\n```\n"))

    def test_a_shape_in_a_second_shell_string_is_told_to_quote_it_there(self) -> None:
        """A bracket or a pipe there may be a pattern rather than a placeholder."""
        for span, advice in (
            ("bash -c 'deploy release|operational'", "or write the common value there"),
            ("bash -c 'ls|wc -l'", "or space a real pipe"),
            ("bash -c 'ls [--all]'", "or leave it out where it is an optional flag"),
            ("bash -c 'ls [RepoName]'", 'or write "<RepoName>" there'),
            ("ssh '<host>' grep '[Ee]rror' log", "quote it inside that string, as a pattern is"),
            ("bash -c 'ls <dir>'", "quote it inside that string, so the second shell receives"),
        ):
            with self.subTest(span=span):
                found = self.hits(f"Run `{span}` here.\n")
                self.assertEqual(1, len(found), found)
                self.assertIn(advice, found[0][1])
                self.assertIn("hands a second shell", found[0][1])

    def test_a_placeholder_the_first_shell_reports_is_reported_once(self) -> None:
        for span in ("ssh '<host>' ls [RepoName]", "ssh '<host>' ls \"$d\"/<name>"):
            with self.subTest(span=span):
                found = self.hits(f"Run `{span}` here.\n")
                self.assertEqual(1, len(found), found)
                self.assertIn("in a copy-and-run command", found[0][1])

    def test_a_second_shell_wrapped_across_a_span_line_is_read(self) -> None:
        for text in (
            "Run `sudo sh -c\n'echo on > <file>'` here.\n",
            "Run `ssh '<host>'\n'ls <file>'` here.\n",
            "Run `ssh '<host>' sudo sh -c\n\"'ls <file>'\"` here.\n",
        ):
            with self.subTest(text=text):
                self.assertEqual([2], self.lines(text))

    def test_the_command_ssh_joins_stays_one_line(self) -> None:
        fence = "```sh\nssh '<host>' sudo sh -c \\\n  \"'ls <dir>'\"\n```\n"
        self.assertEqual([3], self.lines(fence))
        self.assertEqual([], self.lines("Run `ssh '<host>' echo\nsh -c \"'ls <dir>'\"` here.\n"))

    def test_a_span_break_inside_a_quoted_ssh_word_renders_as_a_space(self) -> None:
        self.assertEqual([1], self.lines("Run `ssh '<host>' 'sudo sh -c\n\"ls <file>\"'` here.\n"))
        self.assertEqual([], self.lines("Run `ssh '<host>' 'echo # note\n<file>'` here.\n"))

    def test_a_launcher_name_alone_opens_no_command_span(self) -> None:
        """A device console's `time` is prose, so a launcher is read only inside a command."""
        self.assertEqual([], self.hits("Then type `time <epoch_seconds>` at the console.\n"))
        self.assertEqual([2], self.lines("```sh\nnice -n 5 dash -c 'ls <dir>'\n```\n"))

    def test_a_second_shell_after_a_heredoc_label_is_read(self) -> None:
        """The first shell takes the quoted string literally, so only the second shell reports it."""
        text = "```sh\ncat <<'END' | sudo sh -c 'cat > <file>'\nbody\nEND\n```\n"
        found = self.hits(text)
        self.assertEqual([2], [n for n, _ in found])
        self.assertIn("the string 'sh' hands", found[0][1])

    def test_a_quotation_after_a_heredoc_label_is_literal(self) -> None:
        """The rest of a heredoc's opening line is read as any command is, so its twin still fails."""
        for rest, expected in (
            ('| tee "<file>"', []),
            ("| tee '<file>'", []),
            ("| tee <file>  # <note>", [2]),
        ):
            with self.subTest(rest=rest):
                text = f"```sh\ncat <<'END' {rest}\nbody\nEND\n```\n"
                self.assertEqual(expected, self.lines(text))
        text = "```sh\ncat <<'END' - <<'TWO' | tee \"<file>\"\none\nEND\ntwo\nTWO\n```\n"
        self.assertEqual([], self.lines(text))

    def test_a_second_shell_after_a_reserved_word_is_read(self) -> None:
        text = "```sh\nif ssh '<host>' 'test -d <dir>'; then echo ok; fi\n```\n"
        self.assertEqual([2], self.lines(text))

    def test_the_rule_gates_by_default(self) -> None:
        """CI passes no `--check`, so only a default rule reaches a pull request."""
        self.assertIn("paste-safe", prose_lint.DEFAULT_RULES)

    def test_a_code_file_is_not_read(self) -> None:
        path = self.tmp / "a.py"
        path.write_text("# Run `gh pr view <number>` here.\nx = 1\n", encoding="utf-8")
        self.assertEqual([], prose_lint.check_file(path, {"paste-safe"}))


class TestLexerDispatch(BaitCase):
    """Which lexer a file reads through, and the language data each lexer maps to."""

    def test_a_format_with_no_comment_syntax_is_skipped(self) -> None:
        for name in ("a.lock", "a.csv", "a.txt"):
            with self.subTest(file=name):
                self.assertEqual([], self.flag(name, f"// {self.RUN_ON}\n"))

    def test_a_form_carries_only_in_the_syntax_that_has_it(self) -> None:
        """A YAML plain scalar's apostrophe is not a string, and a TOML file has no heredoc.

        Carrying either would blank every line below it, and a rule that reads nothing reports
        nothing, so the file would go quiet rather than fail.
        """
        for name, opener in (
            ("a.yml", "key: don't"),
            ("a.toml", "s = 'unclosed"),
            ("a.toml", "cat <<EOF"),
            ("a.ini", "k = don't"),
        ):
            with self.subTest(file=name, opener=opener):
                self.assertEqual(
                    ["comment-wrap"], self.flag(name, f"{opener}\n# {self.BAIT}\n// {self.BAIT}\n")
                )

    def test_a_file_name_selects_its_lexer(self) -> None:
        """The data file's own mapping first, then Pygments by file name."""
        for name, lexer in (
            ("x.sh", "bash"),
            ("x.bash", "bash"),
            ("x.yml", "yaml"),
            ("x.yaml", "yaml"),
            ("x.ps1", "powershell"),
            ("x.cs", "csharp"),
            ("x.py", "python"),
            ("X.PY", "python"),
            ("x.toml", "toml"),
            ("x.json", "json"),
            ("x.jsonc", "json"),
            ("x.code-workspace", "json"),
            ("x.csproj", "xml"),
            ("x.scss", "css"),
            ("Dockerfile", "bash"),
            ("pre-commit", "bash"),
            (".editorconfig", "ini"),
            (".gitignore", "bash"),
            ("x.md", "markdown"),
            ("X.MD", "markdown"),
            ("x.html.j2", "html+django"),
            ("x.yaml.j2", "yaml+jinja"),
            ("x.j2", "django"),
            ("x.jinja", "django"),
            ("x.jinja2", "django"),
        ):
            with self.subTest(name=name):
                self.assertEqual(lexer, prose_lint.lexer_name(Path(name), ""))

    def test_a_shebang_selects_the_lexer_of_an_extensionless_script(self) -> None:
        """An extensionless script names its interpreter, through `env` or with its version."""
        for first, lexer in (
            ("#!/usr/bin/env python3", "python"),
            ("#!/bin/sh", "bash"),
            ("#!/usr/bin/env -S pwsh -NoProfile", "powershell"),
            ("", "bash"),
        ):
            with self.subTest(first=first):
                self.assertEqual(lexer, prose_lint.lexer_name(Path("tool"), first))

    def test_a_uv_run_shebang_selects_python(self) -> None:
        """`uv` has no lexer of its own, and the script it runs is Python."""
        for first in (
            "#!/usr/bin/env -S uv run --script",
            "#!/usr/bin/env -S uv run",
            "#!/usr/bin/env uv",
            "#!/usr/local/bin/uv run --script",
        ):
            with self.subTest(first=first):
                self.assertEqual("python", prose_lint.lexer_name(Path("tool"), first))

    def test_a_uv_run_script_reads_its_metadata_block_as_python(self) -> None:
        """The extensionless script gets the exemption a `.py` name would give it."""
        block = '# /// script\n# requires-python = ">=3.13"\n# ///\nvalue = 1\n'
        text = "#!/usr/bin/env -S uv run --script\n" + block
        self.assertEqual([], self.kinds(text, {"comment-added"}, name="tool"))

    def test_a_shebang_assignment_is_not_the_interpreter(self) -> None:
        first = "#!/usr/bin/env -S PYTHONWARNINGS=error python3"
        self.assertEqual("python", prose_lint.lexer_name(Path("tool"), first))

    def test_a_file_name_outranks_a_shebang(self) -> None:
        self.assertEqual("python", prose_lint.lexer_name(Path("x.py"), "#!/bin/bash"))

    def test_a_shebang_outranks_a_template_suffix(self) -> None:
        """A template of a script keeps the script's own comments, which the template lexer drops."""
        self.assertEqual("bash", prose_lint.lexer_name(Path("run.sh.j2"), "#!/bin/bash"))
        self.assertEqual("django", prose_lint.lexer_name(Path("run.sh.j2"), ""))

    def test_every_jinja_lexer_pygments_knows_names_a_language(self) -> None:
        """Pygments picks a template's lexer by its inner suffix, before the data's template map."""
        names: list[str] = [
            a[0] for _, a, _, _ in get_all_lexers() if any("django" in n or "jinja" in n for n in a)
        ]
        self.assertIn("html+django", names)
        for lexer in names:
            with self.subTest(lexer=lexer):
                self.assertIsNotNone(prose_lint.language_of(lexer))

    def test_a_format_holding_no_comments_is_plain_without_a_note(self) -> None:
        """A lock file or a table has no comment syntax at all, so nothing is missing from it."""
        for name in ("data.lock", "data.csv", "notes.txt", "image.svg"):
            with self.subTest(name=name):
                self.assertIsNone(prose_lint.lexer_name(Path(name), ""))
                self.assertFalse(prose_lint.extract(Path(name), "# Two things. Here.\n")[2])

    def test_a_lexer_the_data_declares_no_language_for_is_read_as_plain_text(self) -> None:
        """Pygments knowing a format is not the gate knowing its comment markers."""
        for name in ("x.unknownsuffix", "x.go", "x.bat"):
            with self.subTest(name=name):
                plain: list[Path] = []
                path = self.tmp / name
                path.write_text("// Two things. Here.\n# Two things. Here.\n", encoding="utf-8")
                found = prose_lint.check_file(path, {"comment-wrap", "comment-case"}, plain=plain)
                self.assertEqual([], found)
                self.assertEqual([path], plain)

    def test_every_language_names_lexers_that_exist(self) -> None:
        """A misspelled lexer would silently read its files as plain text."""
        for language, spec in prose_lint.BASE["languages"].items():
            for lexer in spec["lexers"]:
                with self.subTest(language=language, lexer=lexer):
                    self.assertIsNotNone(prose_lint.lexer_for(lexer))

    def test_every_file_mapping_names_a_declared_language(self) -> None:
        """A mapping to a lexer with no language would read its files as plain text."""
        files = prose_lint.BASE["files"]
        named = [
            *files["suffix"].values(),
            *files["name"].values(),
            *files["runner"].values(),
            *files["template"].values(),
            files["extensionless"],
        ]
        for lexer in named:
            with self.subTest(lexer=lexer):
                self.assertIsNotNone(prose_lint.language_of(lexer))
        for spec in prose_lint.BASE["languages"].values():
            for nested in spec.get("nested", ()):
                with self.subTest(nested=nested):
                    self.assertIsNotNone(prose_lint.language_of(nested["lexer"]))

    def test_the_languages_cover_a_plausible_number_of_lexers(self) -> None:
        """A table that shrank would make every case above pass by reading nothing."""
        declared = {lexer for s in prose_lint.BASE["languages"].values() for lexer in s["lexers"]}
        self.assertGreaterEqual(len(declared), 20)


class TestPythonLanguage(BaitCase):
    """Python extraction: comments, docstrings, and the trailing directives a checker reads."""

    COMMENT_RULES: ClassVar[set[str]] = {"comment-wrap", "comment-case", "comment-added"}

    def test_the_prose_in_front_of_a_trailing_directive_is_judged(self) -> None:
        """A Python checker reads the directive, and the prose in front of it is still prose."""
        both = ["comment-wrap", "comment-case", "comment-added"]
        for text, expected in (
            ("# A new prose comment the reviewer never sees.  # noqa\n", ["comment-added"]),
            ("# two sentences here. Another one follows.  # noqa: E501\n", both),
            ("x = 1  # two sentences here. Another one follows.  # noqa\n", ["comment-wrap"]),
            (
                "x = 1  # two sentences here. Another one follows.  # type: ignore[arg-type]\n",
                ["comment-wrap"],
            ),
            ("# two sentences here. Another one follows.  # pylint: disable=no-member\n", both),
            ("# two sentences here. Another one follows, pylint: disable=no-member\n", both),
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(expected, self.kinds(text, self.COMMENT_RULES, name="tool.py"))

    def test_a_trailing_directive_does_not_make_prose_read_as_configuration(self) -> None:
        """A directive's code ends the body where a full stop would, so the cut comes first."""
        text = (
            "# Note: two sentences here. Another one follows.  # noqa: E501\n"
            "# Note: the value is read once.  # noqa: E501\n"
        )
        self.assertEqual(["comment-wrap"], self.kinds(text, {"comment-wrap"}, name="tool.py"))

    def test_what_is_left_before_a_directive_keeps_its_exemptions(self) -> None:
        """The space in front of the directive is cut with it, so an address or a key is still exempt."""
        for text in (
            "# https://example.com/a/very/long/reference/path  # noqa: E501\n",
            "# Note:  # noqa: E501\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, self.COMMENT_RULES, name="tool.py"))

    def test_each_trailing_form_ends_what_is_judged(self) -> None:
        """A sentence after the directive is cut with it, whichever form it is and however the suffix is cased."""
        for name, text in (
            ("tool.py", "x = 1  # Read the row once. pylint: disable=no-member\n"),
            ("tool.py", "x = 1  # Read the row.  # type: ignore. Another one follows.\n"),
            ("tool.py", "x = 1  # Read the row.  # type:ignore. Another one follows.\n"),
            ("tool.py", "x = 1  # Read the row.  # noqa. Another one follows.\n"),
            ("TOOL.PY", "x = 1  # Read the row.  # noqa. Another one follows.\n"),
            ("tool.py", "x = 1  # Read the row.  # NOQA. Another one follows.\n"),
            ("tool.py", "x = 1  # Read the row.  # NoQA: E501. Another one follows.\n"),
            ("tool.py", "x = 1  # Read the row.  # nopep8. Another one follows.\n"),
            ("tool.py", "x = 1  # Read the row.  # NoPep8: E501. Another one follows.\n"),
        ):
            with self.subTest(name=name, text=text.strip()):
                self.assertEqual([], self.kinds(text, self.COMMENT_RULES, name=name))

    def test_a_trailing_directive_alone_is_still_exempt(self) -> None:
        """What is left once the directive is cut is empty or a directive already exempt."""
        for text in (
            "x = 1  # noqa\n",
            "x = 1  # pylint: disable=no-member\n",
            "x = 1  # type: ignore  # noqa: E501\n",
            "# noqa: E501  # noqa\n",
            "#  # noqa\n",
            "#  # NOPEP8\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual([], self.kinds(text, self.COMMENT_RULES, name="tool.py"))

    def test_a_trailing_directive_is_prose_outside_python(self) -> None:
        """No other language's checker reads these forms, so a mention of one is part of the sentence."""
        both = ["comment-wrap", "comment-case", "comment-added"]
        for name, text in (
            ("a.toml", "# two sentences here. Each line carries a `# noqa` marker.\n"),
            ("a.yml", "# two sentences here. Another one follows.  # noqa\n"),
            ("run.sh", "# two sentences here. Another one follows, pylint: disable=no-member\n"),
        ):
            with self.subTest(name=name):
                self.assertEqual(both, self.kinds(text, self.COMMENT_RULES, name=name))

    def test_the_sentence_after_a_mention_is_judged_outside_python(self) -> None:
        """Only a Python file is cut at the directive, so a run-on after a mention elsewhere is caught."""
        text = "# Each line carries a `# noqa` marker. Another sentence follows.\n"
        for name, expected in (
            ("a.yml", ["comment-wrap", "comment-added"]),
            ("a.toml", ["comment-wrap", "comment-added"]),
            ("tool.py", ["comment-added"]),
        ):
            with self.subTest(name=name):
                self.assertEqual(expected, self.kinds(text, self.COMMENT_RULES, name=name))

    def test_a_trailing_marker_must_be_the_whole_directive_word(self) -> None:
        for text in (
            "x = 1  # Read the row.  # noqable. Another one follows.\n",
            "x = 1  # Read the row mypylint: once. Another one follows.\n",
        ):
            with self.subTest(text=text.strip()):
                self.assertEqual(
                    ["comment-wrap"], self.kinds(text, self.COMMENT_RULES, name="tool.py")
                )

    def test_a_directive_named_mid_sentence_leaves_no_wrap(self) -> None:
        """The sentence goes on past a directive it names, so the next line does not continue it."""
        for text, expected in (
            ("# Suppress with `# noqa: E501` where needed.\n# max_len - the longest line.\n", []),
            ("# Lines carry a `# noqa` marker.\n# flake8 reads it.\n", [(2, "comment-case")]),
            (
                "# A sentence that keeps  # noqa\n# going onto the next line.\n",
                [(1, "comment-wrap")],
            ),
        ):
            with self.subTest(text=text.strip()):
                path = self.tmp / "tool.py"
                path.write_text(text, encoding="utf-8")
                found = prose_lint.check_file(path, {"comment-wrap", "comment-case"})
                self.assertEqual(expected, [(n, kind) for n, kind, _ in found])

    def test_an_uppercase_python_suffix_is_read_as_python(self) -> None:
        """A `#` inside a triple-quoted string is not a comment, whatever case the suffix is in."""
        text = '"""\n# two sentences here. Another one follows.\n"""\n'
        for name in ("tool.py", "Tool.PY"):
            with self.subTest(name=name):
                self.assertEqual([], self.kinds(text, {"comment-wrap", "comment-case"}, name=name))

    def test_a_docstring_is_the_first_statement_of_a_body_only(self) -> None:
        """A later string statement is an expression, and the gate reads it as code."""
        text = (
            '"""Module."""\n'
            "def f(x: int = (1)) -> dict[str, int]:\n"
            '    """Function."""\n'
            '    """Not a docstring."""\n'
            "class C:\n"
            "    r'''Class.'''\n"
        )
        units, _fenced, _plain = prose_lint.extract(Path("a.py"), text)
        got = [(u.lines[0].number, u.lines[0].text) for u in units if u.kind == "docstring"]
        self.assertEqual([(1, '"""Module."""'), (3, '"""Function."""'), (6, "r'''Class.'''")], got)

    def test_a_repeated_marker_comes_off_and_a_shebang_is_no_comment(self) -> None:
        text = "#!/usr/bin/env python3\n## Heading words\n"
        self.assertEqual([(2, "Heading words", True)], self.comments("a.py", text))

    def test_a_file_that_does_not_parse_is_still_lexed(self) -> None:
        """The lexer never refuses a file, so a half-written one is read rather than skipped."""
        self.assertEqual(
            [(2, "Two things. Here.", True)],
            self.comments("a.py", "def f(:\n# Two things. Here.\n"),
        )


class TestHashLanguage(BaitCase):
    """Bash and the other `#` languages: strings, heredocs, and parameter expansion."""

    def test_a_shell_quote_that_does_not_close_spans_lines(self) -> None:
        """Either quote form carries, and the line that closes it gives back what follows."""
        for quote in ('"', "'"):
            with self.subTest(quote=quote):
                self.assertEqual(
                    [], self.flag("a.sh", f"s={quote}line one\n# {self.BAIT}\nline three{quote}\n")
                )
                self.assertEqual(
                    ["comment-wrap"],
                    self.flag("a.sh", f"s={quote}line one\nline two{quote}  # {self.BAIT}\n"),
                )

    def test_a_shell_single_quoted_string_takes_no_backslash_escape(self) -> None:
        """Read with C escape rules the trailing backslash eats the closing quote.

        The string would then carry into every line below it. That is the failure the C# verbatim
        form already had within a line, one newline further on.
        """
        self.assertEqual(["comment-wrap"], self.flag("a.sh", f"p='C:\\tmp\\'\n# {self.BAIT}\n"))

    def test_a_shell_backslash_outside_a_string_escapes_the_next_character(self) -> None:
        r"""`'\''` is how shell embeds a quote in a single-quoted string, and it balances.

        Read without the outside-string escape it leaves one quote open. That quote then carries and
        blanks every line below it - a rule that reads nothing reports nothing.
        """
        self.assertEqual(["comment-wrap"], self.flag("a.sh", f"echo 'don'\\''t'\n# {self.BAIT}\n"))

    def test_a_heredoc_runs_from_its_label_to_the_line_that_repeats_it(self) -> None:
        """Bare, quoted, and tab-stripping openers all name the same label."""
        for opener in ("<<EOF", "<<'EOF'", '<<"EOF"', "<<-EOF", "<< EOF"):
            with self.subTest(opener=opener):
                self.assertEqual(
                    ["comment-wrap"],
                    self.flag("a.sh", f"cat {opener}\n# {self.BAIT}\nEOF\n# {self.BAIT}\n"),
                )

    def test_only_the_exact_terminator_ends_a_heredoc(self) -> None:
        """An indented line is body content, and ending there resumes scanning inside the string.

        `<<-` strips leading tabs and nothing else, so a space-indented line is body under either
        form. The bait sits on the line after the near-miss, which a premature end reports.
        """
        for opener, near_miss in (
            ("<<EOF", "  EOF"),
            ("<<EOF", "\tEOF"),
            ("<<-EOF", "  EOF"),
            ("<<EOF", "EOF_NOT"),
        ):
            with self.subTest(opener=opener, near_miss=repr(near_miss)):
                self.assertEqual(
                    [], self.flag("a.sh", f"cat {opener}\n{near_miss}\n# {self.BAIT}\n")
                )

    def test_a_tab_indented_terminator_ends_a_dash_heredoc(self) -> None:
        """That is the whole point of `<<-`, so refusing it would run the heredoc to end of file."""
        self.assertEqual(
            ["comment-wrap"], self.flag("a.sh", f"cat <<-EOF\n\tbody\n\tEOF\n# {self.BAIT}\n")
        )

    def test_a_here_string_and_a_quoted_marker_do_not_open_a_heredoc(self) -> None:
        """`<<<` is one line, and a `<<` inside a string or a comment is text."""
        for line in ('jq -r ".x" <<<"$out"', 'echo "cat <<EOF"', "# Match a <<EOF here"):
            with self.subTest(line=line):
                self.assertEqual(["comment-wrap"], self.flag("a.sh", f"{line}\n# {self.BAIT}\n"))

    def test_a_parameter_expansion_hash_opens_no_comment(self) -> None:
        """A `#` after `$` or `${` is bash naming a count, so neither spelling reads as a comment."""
        for text in ("count=${#items[@]}\n", 'echo "${#items[@]} open."\n', "echo $#\n"):
            with self.subTest(line=text):
                self.assertEqual([], self.comments("a.sh", text))
        self.assertEqual(
            [(1, "Count the open items.", False)],
            self.comments("a.sh", "count=${#items[@]} # Count the open items.\n"),
        )

    def test_a_heredoc_ends_only_on_its_terminator_line(self) -> None:
        """A later mention of the label, `$STUB_DIR` for `STUB`, is body text."""
        text = "cat >x <<'STUB'\n$STUB_DIR\n# Body.\nSTUB\n# After the body.\n"
        self.assertEqual([(5, "After the body.", True)], self.comments("a.sh", text))

    def test_toml_reads_its_hash_comments(self) -> None:
        self.assertEqual(["comment-wrap"], self.flag("a.toml", 'k = "v"  # Two things. Here.\n'))

    def test_a_shift_is_no_heredoc(self) -> None:
        """A label opens on a letter, so `<< 2` inside arithmetic hides nothing after it."""
        self.assertEqual([(2, "After.", True)], self.comments("a.sh", "(( x << 2 ))\n# After.\n"))


class TestYamlLanguage(BaitCase):
    """YAML extraction, its block and quoted scalars, and the scalars it lexes again."""

    def test_a_yaml_block_scalar_is_data_until_the_indentation_drops(self) -> None:
        """Every header form opens one, and the line that dedents is code again."""
        for header in ("key: |", "key: >", "key: |-", "key: >-", "key: |2", "  - |"):
            with self.subTest(header=header):
                self.assertEqual(
                    ["comment-wrap"],
                    self.flag(
                        "a.yml",
                        f"{header}\n    # {self.BAIT}\n\n    still data\nnext: 1  # {self.BAIT}\n",
                    ),
                )

    def test_a_run_scalar_stays_a_script_the_comment_rules_govern(self) -> None:
        """Its `#` lines are shell comments, so treating the block as data would stop linting them.

        A data key holds text the reader cannot edit, which is the case the block rule is for.
        The chomping and indent indicators ride along on the header, so every form of it counts.
        """
        for header in (
            "run: |",
            "run: |-",
            "run: |+",
            "run: |2",
            "run: >",
            "run: >-",
            "      run: |",
            "      - run: |",
        ):
            with self.subTest(header=header):
                self.assertEqual(
                    ["comment-wrap"], self.flag("a.yml", f"{header}\n        # {self.BAIT}\n")
                )
        # The exemption is anchored to the key, so a key merely ending in the word is still data.
        for header in (
            "files: |",
            "files: |-",
            "tags: >-",
            "dry run: |",
            "first run: |-",
            "post-run: |",
        ):
            with self.subTest(header=header):
                self.assertEqual([], self.flag("a.yml", f"{header}\n  # {self.BAIT}\n"))

    def test_a_pipe_that_is_not_a_block_header_opens_nothing(self) -> None:
        """A plain scalar ending in a pipe is a value, not a block indicator."""
        self.assertEqual(["comment-wrap"], self.flag("a.yml", f"key: a | b\n# {self.BAIT}\n"))

    def test_a_yaml_quote_delimits_only_at_the_start_of_a_value(self) -> None:
        """A plain scalar's apostrophe is text, so reading it as an opener hides a real comment.

        The masked span would run from the apostrophe to the end of the line, taking the trailing
        `#` with it. This repo's own workflow YAML carries the pattern (`the merge-bot's ...`). A
        quote that does open one is preceded by the `:`, the sequence dash, or a flow indicator.
        """
        for code in (
            "key: don't",
            "name: Don't do this",
            "key: [don't, 'x']",
            "key: 'quoted'",
            "  - 'item'",
            'key: "don\'t"',
            "key: {k: 'v'}",
        ):
            with self.subTest(code=code):
                self.assertEqual(["comment-wrap"], self.flag("a.yml", f"{code}  # {self.BAIT}\n"))

    def test_a_single_quoted_yaml_or_toml_scalar_takes_no_backslash_escape(self) -> None:
        r"""A trailing backslash would otherwise consume the closing quote and hide the comment.

        Both languages spell the escape as a doubled quote in the single-quoted form. Both keep the
        backslash escape in the double-quoted one. So the two forms are read differently in the same
        file. The bait is a trailing comment, which only survives a correct read.
        """
        for name, code in (
            ("a.yml", "key: 'C:\\tmp\\'"),
            ("a.yml", "key: 'it''s'"),
            ("a.toml", "s = 'C:\\tmp\\'"),
            ("a.toml", "s = 'it''s'"),
        ):
            with self.subTest(file=name, code=code):
                self.assertEqual(["comment-wrap"], self.flag(name, f"{code}  # {self.BAIT}\n"))
        # The double-quoted form keeps it, so an escaped quote does not close the string early.
        for name, code in (("a.yml", 'key: "a\\"b"'), ("a.toml", 's = "a\\"b"')):
            with self.subTest(file=name, code=code):
                self.assertEqual(["comment-wrap"], self.flag(name, f"{code}  # {self.BAIT}\n"))

    def test_a_parameter_expansion_hash_opens_no_comment_in_a_run_block(self) -> None:
        """A `run:` block is lexed as bash, so a `#` naming a count is code there too."""
        for line in ("count=${#items[@]}", 'echo "::error::${#items[@]} open."', "echo $#"):
            with self.subTest(line=line):
                self.assertEqual([], self.comments("x.yml", f"run: |\n  {line}\n"))
        self.assertEqual(
            [(2, "Count the open items.", False), (3, "Count the open items.", True)],
            self.comments(
                "x.yml", "run: |\n  n=${#a[@]} # Count the open items.\n  # Count the open items.\n"
            ),
        )

    def test_a_run_block_reads_a_heredoc_body_as_code(self) -> None:
        """A workflow's inline script is read whole, as the YAML reading of it always was."""
        text = "run: |\n  python3 - <<'PY'\n  # Two things. Here.\n  PY\n"
        self.assertEqual(["comment-wrap"], self.flag("x.yml", text))

    def test_a_lambda_block_is_read_as_cpp(self) -> None:
        """A C++ comment inside a lambda is judged where it is written, on its file line."""
        text = "sensor:\n  - lambda: |-\n      // returns the value.\n      return x;\n"
        path = self.tmp / "x.yaml"
        path.write_text(text, encoding="utf-8")
        self.assertEqual([3], [n for n, _, _ in prose_lint.check_file(path, {"comment-case"})])

    def test_a_lambda_tag_is_read_as_cpp(self) -> None:
        for text in (
            "on_value:\n  - !lambda |-\n      // Two things. Here.\n",
            "value: !lambda 'return x;  // Two things. Here.'\n",
            "lambda: 'return x;  // Two things. Here.'\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(["comment-wrap"], self.flag("x.yaml", text))

    def test_a_slash_pair_outside_a_lambda_is_data(self) -> None:
        self.assertEqual([], self.flag("x.yaml", "url: |\n  // Two things. Here.\n"))

    def test_a_double_quoted_scalar_spans_lines(self) -> None:
        """YAML lets one continue onto the next line, so a `#` inside it is text."""
        self.assertEqual([], self.flag("x.yml", 'key: "unclosed\n# Two things. Here.\n"\n'))

    def test_a_comment_after_a_block_indicator_leaves_the_script_read(self) -> None:
        text = "run: | # Install.\n  # lower case.\n"
        self.assertEqual(["comment-case"], self.kinds(text, {"comment-case"}, name="x.yml"))


class TestPowerShellLanguage(BaitCase):
    """PowerShell extraction: here-strings, both quote forms, and help blocks."""

    def test_a_powershell_here_string_spans_lines_in_both_quote_forms(self) -> None:
        """It opens on `@"` or `@'` at the end of a line and closes on the matching token."""
        for quote in ('"', "'"):
            with self.subTest(quote=quote):
                self.assertEqual(
                    [], self.flag("a.ps1", f"$s = @{quote}\n# {self.BAIT}\n{quote}@\n")
                )
                # The closing line gives back what follows the token, as a closing quote does.
                self.assertEqual(
                    ["comment-wrap"],
                    self.flag("a.ps1", f"$s = @{quote}\nbody\n{quote}@  # {self.BAIT}\n"),
                )

    def test_a_powershell_double_quoted_string_is_escaped_and_doubling_at_once(self) -> None:
        """Its escape is a backtick, and it also embeds the delimiter by doubling it.

        Neither property implies the other, so both are read per string. Missing the backtick ends
        the string on the escaped quote, and reading a backslash as an escape consumes the closing
        one. The single-quoted form takes no backtick escape, so its escape is doubling only.
        """
        for code in ('$s = "a`"b"', '$s = "a""b"', "$s = 'a`'", "$s = 'a''b'", '$p = "C:\\tmp\\"'):
            with self.subTest(code=code):
                self.assertEqual(["comment-wrap"], self.flag("a.ps1", f"{code}  # {self.BAIT}\n"))

    def test_a_here_string_closes_only_on_a_token_at_the_start_of_the_line(self) -> None:
        """PowerShell requires the closer at column 0, so an indented one is here-string content."""
        self.assertEqual(
            [], self.flag("a.ps1", f'$s = @"\n  "@ is not the closer\n# {self.BAIT}\n"@\n')
        )

    def test_a_powershell_quote_carries_because_the_escape_is_a_backtick(self) -> None:
        """A backslash is an ordinary character there, so it cannot consume the closing quote."""
        self.assertEqual([], self.flag("a.ps1", f'$s = "line one\n# {self.BAIT}\nline three"\n'))
        self.assertEqual(
            ["comment-wrap"], self.flag("a.ps1", '$p = "C:\\tmp\\"  # ' + self.BAIT + "\n")
        )

    def test_a_string_opens_from_code_after_a_closed_block_comment(self) -> None:
        """The code a line holds is every span outside its comments, not only the first one.

        Reading only the code before the first marker misses an opener that sits after a block
        comment that closed on the same line. The here-string then falls back to an ordinary
        carried quote, which the first quote in its body closes, and scanning resumes inside it.
        """
        for opener in ('<# Note. #> $s = @"', '$s = @"'):
            with self.subTest(opener=opener):
                self.assertEqual(
                    [], self.flag("a.ps1", f'{opener}\nhe said "hi\n# {self.BAIT}\n"@\n')
                )

    def test_a_string_does_not_open_under_a_block_comment(self) -> None:
        """The block comment owns the lines below, so its text cannot open one."""
        self.assertEqual(
            ["comment-wrap", "comment-wrap"],
            self.flag("a.ps1", f'<# Note @"\n   {self.BAIT} #>\n$x = 1 # {self.BAIT}\n'),
        )

    def test_a_help_block_is_one_comment_through_its_keywords(self) -> None:
        """The lexer splits a help block at `.SYNOPSIS`, which is still text inside the comment."""
        found = self.comments("a.ps1", "<#\n.SYNOPSIS\nThe tool.\n#>\n")
        self.assertEqual(
            [(1, ""), (2, ".SYNOPSIS"), (3, "The tool."), (4, "")], [f[:2] for f in found]
        )


class TestCLanguage(BaitCase):
    """The C family: C, C++, C#, JavaScript, and JSON with its comments."""

    def test_json_carries_comments_because_jsonc_is_what_ships(self) -> None:
        """VS Code tasks, devcontainer, and workspace files ship comments under a plain .json name."""
        for name in ("a.json", "a.code-workspace", "a.jsonc"):
            with self.subTest(file=name):
                self.assertEqual(["comment-wrap"], self.flag(name, f"// {self.RUN_ON}\n"))

    def test_a_closed_block_doc_gives_the_rest_of_the_line_back(self) -> None:
        """CODESTYLE owns the documentation comment, not the line it happens to sit on.

        A line doc comment does run to end of line, so only the block form gives anything back.
        """
        self.assertEqual([], self.flag("a.cs", f"/** {self.RUN_ON} */\n"))
        self.assertEqual([], self.flag("a.cs", f"/// {self.RUN_ON} // and more\n"))
        self.assertEqual(["comment-wrap"], self.flag("a.cs", "/** Docs. */ // Two things. Here.\n"))

    def test_a_multi_line_doc_block_owns_every_line_until_it_closes(self) -> None:
        """A marker in documentation text is prose, so scanning those lines invents comments.

        The closing line still gives back what follows the closer, which is the one finding here.
        """
        self.assertEqual(
            ["comment-wrap"],
            self.flag(
                "a.cs",
                "/** Docs start\n"
                " * // Two things. Here.\n"
                " * /* not an opener\n"
                " */ // Two things. Here.\n",
            ),
        )

    def test_a_verbatim_string_spans_lines(self) -> None:
        """It is the one string form here that carries, so masking per line invents comments.

        The line that closes it still gives back what follows the quote.
        """
        # The marker on the second line is string content, so nothing is reported.
        self.assertEqual(
            [], self.flag("a.cs", 'var s = @"line one\n// Two things. Here.\nline three";\n')
        )
        # The line that closes it still gives back the comment after the quote.
        self.assertEqual(
            ["comment-wrap"],
            self.flag("a.cs", 'var s = @"line one\nline two"; // Two things. Here.\n'),
        )
        # A plain string ends on its own line, so the next line is ordinary code.
        self.assertEqual(
            ["comment-wrap"], self.flag("a.cs", 'var s = "line one";\n// Two things. Here.\n')
        )
        # Closing one and opening another leaves real code between them, which is not string content.
        self.assertEqual(
            ["comment-wrap"],
            self.flag(
                "a.cs",
                'var s = @"start\n'
                'end"; /* Two things. Here. */ var t = @"open again\n'
                'still string";\n',
            ),
        )

    def test_a_quote_in_comment_text_is_prose_rather_than_a_string(self) -> None:
        """Masking the comment too lets its quote open a string that blanks the markers after it.

        Within the line that costs the block its closer, and across lines the state carries and
        blanks every marker below until something closes it.
        """
        self.assertEqual(
            ["comment-wrap"],
            self.flag("a.cs", 'code(); /* note @"x */ code2(); // Two things. Here.\n'),
        )
        # Each block line is its own sentence, so the two findings are the recovered comments.
        self.assertEqual(
            ["comment-wrap", "comment-wrap"],
            self.flag(
                "a.cs",
                '/* A note about @"paths.\n'
                "   And more. */ // Two things. Here.\n"
                "var x = 1; // Two things. Here.\n",
            ),
        )

    def test_every_comment_on_a_line_is_read_not_just_the_first(self) -> None:
        """A ceiling can only describe the first comment, so a later one was unreachable.

        Each case puts the offending sentence in the second comment, which a scan that stops at
        the first reports as clean.
        """
        for name, text in (
            ("a.cs", "var x = 1; /* Note. */ // Two things. Here.\n"),
            ("a.cs", "/* Note. */ /* Two things. Here. */\n"),
            ("a.cs", "/* Start here.\n   Still going. */ // Two things. Here.\n"),
        ):
            with self.subTest(line=text.split("\n")[0]):
                self.assertEqual(["comment-wrap"], self.flag(name, text))

    def test_a_verbatim_string_keeps_its_own_closing_quote(self) -> None:
        """A backslash is ordinary inside one and a doubled quote is the escape.

        Read with C escape rules the string never closes, so the masker blanks the rest of the
        line and the trailing comment goes unseen.
        """
        # Ending in a backslash, the string swallows its closing quote and hides a real comment.
        self.assertEqual(
            ["comment-wrap"], self.flag("a.cs", 'var p = @"C:\\tmp\\"; // Two things. Here.\n')
        )
        # Reading a doubled quote as a close then a reopen puts string content outside the string.
        self.assertEqual(
            [], self.flag("a.cs", 'var s = @"a""// One thing. Another thing.""b"; // ok\n')
        )
        # An interpolated one is spelled either way round, and only one of them abuts the quote.
        for text in (
            'var s = $@"C:\\tmp\\"; // Two things. Here.\n',
            'var s = @$"C:\\tmp\\"; // Two things. Here.\n',
        ):
            with self.subTest(line=text.strip()):
                self.assertEqual(["comment-wrap"], self.flag("a.cs", text))

    def test_only_a_c_style_continuation_loses_its_leading_asterisk(self) -> None:
        """The `*` continuing a `/* */` line is punctuation, and anywhere else it is prose."""
        for name, text in (
            ("a.md", "<!-- *emphasis* leads here -->\n"),
            ("a.ps1", "<# *emphasis* leads here #>\n"),
            ("a.cs", "/* *emphasis* leads here */\n"),
        ):
            with self.subTest(file=name):
                self.assertEqual([], self.flag(name, text))
        self.assertEqual(
            [(1, "Start here.", True), (2, "Still going.", True)],
            self.comments("a.cs", "/* Start here.\n * Still going. */\n"),
        )
        for text, body in (
            (" * **bold** here */", "**bold** here"),
            (" **bold** here */", "**bold** here"),
            (" *emphasis* here */", "*emphasis* here"),
        ):
            with self.subTest(line=text):
                found = self.comments("a.cs", f"/* Start.\n{text}\n")
                self.assertEqual([(1, "Start.", True), (2, body, True)], found)

    def test_a_string_hides_a_marker_in_every_c_like_language(self) -> None:
        """A C escape still hides a marker, and a quote inside a string opens nothing."""
        for name, text in (
            ("a.cs", 'var s = "// Two things. Here.";\n'),
            ("a.c", 'char *s = "/* Two things. Here. */";\n'),
            ("a.json", '{"a": "// Two things. Here."}\n'),
        ):
            with self.subTest(file=name):
                self.assertEqual([], self.flag(name, text))
        for name, text in (
            ("a.cs", 'var s = "a\\"b"; // Two things. Here.\n'),
            ("a.cs", "var s = 'a';  // Two things. Here.\n"),
            ("a.c", "char c = '\"';  // Two things. Here.\n"),
        ):
            with self.subTest(file=name, text=text):
                self.assertEqual(["comment-wrap"], self.flag(name, text))

    def test_a_documentation_comment_is_its_own_unit(self) -> None:
        """A `///` or `/**` comment is a documentation comment, which only `issue-ref` reads."""
        units, _fenced, _plain = prose_lint.extract(Path("a.cs"), "/// Doc.\n// Code.\n")
        units = sorted(units, key=lambda u: u.lines[0].number)
        self.assertEqual(
            [("doc", 1), ("comment", 2)],
            [(u.kind, u.lines[0].number) for u in units if u.kind in ("doc", "comment")],
        )

    def test_a_collection_expression_is_no_attribute(self) -> None:
        """Pygments read one opening on its own line as an attribute, and its comments with it."""
        text = "int[] a =\n[\n    1, // Two things. Here.\n];\n"
        self.assertEqual(["comment-wrap"], self.flag("a.cs", text))
        text = "[Theory] // Two things. Here.\nvoid T() { }\n"
        self.assertEqual(["comment-wrap"], self.flag("a.cs", text))


class TestCssLanguage(BaitCase):
    """CSS and SCSS, whose comments are block comments only."""

    def test_css_has_block_comments_only(self) -> None:
        """A `//` in CSS is the scheme separator of a URL, not a comment marker."""
        self.assertEqual([], self.flag("a.css", "a { background: url(http://x/y. Z); }\n"))
        self.assertEqual(["comment-wrap"], self.flag("a.css", "/* One thing. Another thing. */\n"))

    def test_a_block_comment_is_read_in_css_and_scss(self) -> None:
        for name in ("a.css", "a.scss"):
            with self.subTest(file=name):
                text = "a { color: red; } /* Two things. Here. */\n"
                self.assertEqual(["comment-wrap"], self.flag(name, text))


class TestMarkupLanguage(BaitCase):
    """XML and HTML comments, and the scripts embedded in HTML."""

    def test_an_xml_comment_is_read(self) -> None:
        for name in ("a.xml", "a.csproj", "a.html"):
            with self.subTest(file=name):
                text = '<a b="x"><!-- Two things. Here. --></a>\n'
                self.assertEqual(["comment-wrap"], self.flag(name, text))

    def test_a_script_comment_inside_html_is_not_read(self) -> None:
        """A comment opening on no marker the language declares belongs to an embedded language."""
        text = "<script>\n// Two things. Here.\n</script>\n<style>/* Two things. Here. */</style>\n"
        self.assertEqual([], self.flag("a.html", text))


class TestJinjaLanguage(BaitCase):
    """Jinja templates, whose `{# ... #}` comments are read and whose tags and expressions are not.

    An HTML, XML, or YAML template's own comments are read as well.
    A CSS, JavaScript, or SQL template's own comments are left out, as an embedded language's are.
    Pygments names a lexer for a template whose inner suffix it knows, such as `.html.j2`.
    A bare `.j2` has none, so the data file names one.
    """

    TEMPLATES = (
        "a.j2",
        "a.jinja",
        "a.jinja2",
        "a.html.j2",
        "a.xml.j2",
        "a.yaml.j2",
        "a.css.j2",
        "a.js.j2",
        "a.sql.j2",
    )

    def test_two_sentences_on_one_comment_line_are_a_violation(self) -> None:
        for name in self.TEMPLATES:
            with self.subTest(file=name):
                text = f"{{{{ value }}}}\n{{# {self.BAIT} #}}\n"
                self.assertEqual(["comment-wrap"], self.flag(name, text))

    def test_a_sentence_over_the_cap_is_a_violation(self) -> None:
        for name in self.TEMPLATES:
            with self.subTest(file=name):
                text = f"{{% if value %}}\n{{# {self.over().capitalize()} #}}\n{{% endif %}}\n"
                self.assertEqual([(2, "sentence-length")], self.found(text, name))

    def test_a_sentence_at_the_cap_is_clean(self) -> None:
        for name in self.TEMPLATES:
            with self.subTest(file=name):
                self.assertEqual([], self.found(f"{{# {self.at_cap().capitalize()} #}}\n", name))

    def test_a_wrapped_comment_sentence_is_a_violation(self) -> None:
        text = "{# The page draws each section on its own, and a reader opens\n   only one. #}\n"
        self.assertEqual(["comment-wrap"], self.flag("a.html.j2", text))

    def test_a_whitespace_control_marker_is_not_comment_text(self) -> None:
        """A `-` trims the whitespace beside its tag, on either end or both."""
        for opener, closer in (("{#-", "-#}"), ("{#-", "#}"), ("{#", "-#}")):
            with self.subTest(opener=opener, closer=closer):
                clean = f"{opener} The value is read once. {closer}\n"
                found = self.comments("a.j2", clean)
                self.assertEqual([(1, "The value is read once.", True)], found)
                bait = f"{opener} {self.BAIT} {closer}\n"
                self.assertEqual(["comment-wrap"], self.flag("a.j2", bait))

    def test_markup_and_expressions_raise_nothing(self) -> None:
        """Only a comment is prose, so text that would fail as one passes as markup or code."""
        text = (
            f"<p>{{{{ {self.BAIT} }}}}</p>\n"
            f"{{% set note = '{self.BAIT} {self.over()}' %}}\n"
            f"<div>{{% if a; b %}}{self.BAIT} {self.over()} - x{{% endif %}}</div>\n"
        )
        rules = set(prose_lint.DEFAULT_RULES) - {"comment-added"}
        for name in self.TEMPLATES:
            with self.subTest(file=name):
                self.assertEqual([], self.kinds(text, rules, name=name))

    def test_an_html_comment_in_an_html_template_is_still_read(self) -> None:
        text = f"<p>{{{{ value }}}}</p><!-- {self.BAIT} -->\n"
        self.assertEqual(["comment-wrap"], self.flag("a.html.j2", text))

    def test_a_yaml_comment_in_a_yaml_template_is_still_read(self) -> None:
        for name in ("a.yaml.j2", "a.sls"):
            with self.subTest(file=name):
                text = f"key: {{{{ value }}}}  # {self.BAIT}\n"
                self.assertEqual(["comment-wrap"], self.flag(name, text))

    def test_a_host_comment_in_a_code_template_is_left_out(self) -> None:
        for name, comment in (
            ("a.css.j2", f"/* {self.BAIT} */"),
            ("a.js.j2", f"// {self.BAIT}"),
            ("a.sql.j2", f"-- {self.BAIT}"),
        ):
            with self.subTest(file=name):
                self.assertEqual([], self.flag(name, f"{{{{ value }}}}\n{comment}\n"))

    def test_the_gate_fails_a_template_comment_at_a_commit_and_against_a_base(self) -> None:
        """The commit hook diffs against what the commit adds to, and CI against the base branch."""
        root = self.tmp / "repo"
        git_as_gate(self.tmp, "init", "-q", "-b", "develop", str(root))
        (root / "base.txt").write_text("base\n", encoding="utf-8")
        git_as_gate(root, "add", "base.txt")
        git_as_gate(root, "commit", "-qm", "base")
        base = git_as_gate(root, "rev-parse", "HEAD")
        page = root / "page.html.j2"
        page.write_text(f"<p>{{{{ value }}}}</p>\n{{# {self.BAIT} #}}\n", encoding="utf-8")
        git_as_gate(root, "add", "page.html.j2")
        for flags, commit in ((["--diff-commit"], True), (["--diff", base], False)):
            with self.subTest(flags=flags):
                status, said = run_gate(["--check", "comment-wrap", *flags, "--", str(page)])
                self.assertEqual(1, status, said)
                self.assertIn("comment-wrap", said)
            if commit:
                git_as_gate(root, "commit", "-qm", "page")


class TestIniLanguage(BaitCase):
    """INI, whose comments open on either marker."""

    def test_both_markers_are_read(self) -> None:
        text = "; Two things. Here.\n\n# Two things. Here.\n"
        self.assertEqual(["comment-wrap", "comment-wrap"], self.flag("a.ini", text))


class TestMarkdown(BaitCase):
    """Markdown extraction through markdown-it-py: code, blocks, HTML, and front matter."""

    def test_an_unpaired_quote_hides_no_later_cell_from_any_rule(self) -> None:
        """Each rule blanks quotations a cell at a time, so an inch mark pairs with nothing later."""
        for rule, cell in (("dash", "a - b"), ("dupword", "the the"), ("spelling", "colour")):
            table = f'| A | B | C |\n| --- | --- | --- |\n| 2" pipe | {cell} | "x" |\n'
            with self.subTest(rule=rule):
                self.assertEqual([rule], self.kinds(table, {rule}))

    def test_a_code_span_reaches_across_no_cell(self) -> None:
        table = "| A | B | C |\n| --- | --- | --- |\n| x `a | p - q | b` |\n"
        self.assertEqual(["dash"], self.kinds(table, {"dash"}))

    def test_structure_is_not_a_sentence(self) -> None:
        """A heading, a link definition, and a blockquote hold no prose sentence.

        A definition's title is no prose. A table cell is, which `TestSentenceLengthRule` covers.
        """
        run = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP + 1))
        for text in (f"# {run}\n", f'[ref]: ./x.md "{run}"\n', f"> {run}\n"):
            with self.subTest(text=text[:20]):
                self.assertEqual([], self.kinds(text, {"sentence-length"}))

    def test_separate_blocks_are_never_joined(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        fence = "```\ncode\n```\n"
        for text in (
            f"- {half}\n- {half}\n",
            f"{half}\n\n{half}\n",
            f"{half}\n# Head\n{half}\n",
            f"{half}\n{fence}{half}\n",
            f"{half}\n| a | b |\n| - | - |\n{half}\n",
        ):
            with self.subTest(text=text[:30]):
                self.assertEqual([], self.found_md(text))

    def test_front_matter_is_not_joined_into_the_body(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        text = f"---\nname: {half}\ndescription: {half}\n...\n{half}.\n"
        self.assertEqual([], self.found_md(text))

    def test_a_long_front_matter_line_is_still_flagged(self) -> None:
        text = f"---\nname: x\ndescription: {self.over_md()}.\n---\nBody.\n"
        self.assertEqual([(3, "sentence-length")], self.found_md(text))

    def test_a_block_level_tag_line_interrupts_a_paragraph(self) -> None:
        a = " ".join(["word"] * 15)
        self.assertEqual([], self.found_md(f"{a}\n<div>\n{a}.\n"))
        text = f"<details>\n<summary>S</summary>\n\n- {a}\n</details>\n{a}.\n"
        self.assertEqual([], self.found_md(text))

    def test_prose_wrapped_in_tags_is_still_measured(self) -> None:
        over = self.over_md()
        flagged = [(1, "sentence-length")]
        self.assertEqual(flagged, self.found_md(f'<p align="center">{over}.</p>\n'))
        self.assertEqual(flagged, self.found_md(f"<summary>{over}.</summary>\n"))
        at_cap = self.sentence_of(prose_lint.SENTENCE_WORD_CAP)
        self.assertEqual([], self.found_md(f'<p align="center">{at_cap}</p>\n'))

    def test_other_block_boundaries_end_a_block(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        cases = {
            "setext": f"{half}\n===\n{half}\n",
            "setext dashes": f"{half}\n---\n{half}\n",
            "thematic": f"{half}\n***\n{half}\n",
            "thematic underscores": f"{half}\n___\n{half}\n",
            "html block": f"<details>\n<summary>{half}</summary>\n{half}\n</details>\n",
            "html comment": f"{half}\n<!-- {half}\n{half} -->\n{half}\n",
            "pipeless table": f"a | b\n--- | ---\n{half} | x\n{half} | y\n\n{half}\n",
            "indented code": f"{half}\n\n    {half}\n    {half}\n\n{half}\n",
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                self.assertEqual([], self.found_md(text))

    def test_an_indented_list_continuation_is_not_code(self) -> None:
        text = f"- Item.\n\n    {self.over_md()}.\n"
        self.assertEqual([(3, "sentence-length")], self.found_md(text))

    def test_inline_html_and_a_tag_inside_a_paragraph_stay_prose(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        for mid in ("<br>", "<number>", "<https://example.test>", "<kbd>x</kbd>"):
            with self.subTest(mid=mid):
                self.assertEqual([(1, "sentence-length")], self.found_md(f"{half}\n{mid} {half}\n"))
        for lead in ("<kbd>x</kbd>", "<number>", "<https://example.test>"):
            self.assertEqual([(1, "sentence-length")], self.found_md(f"{lead} {self.over_md()}.\n"))
        a, c = " ".join(["word"] * 12), " ".join(["word"] * 13)
        self.assertEqual([(1, "sentence-length")], self.found_md(f"{a}\n<br>\n{c}\n"))

    def test_the_html_tag_pattern_masks_the_same_spans_anchored_or_not(self) -> None:
        """markdown-it-py 4.3.0 dropped the `^` its tag pattern opened with, which a slice broke on."""
        tag = r"(?:<[a-z]+>|<!--[\s\S]*?-->)"
        with self.assertRaises(re.error):
            re.compile(tag[1:])
        for shape in (f"^{tag}", tag):
            with self.subTest(shape=shape):
                spans = prose_lint.markdown_span(shape).finditer(r"a <b> `x` c <!-- y --> \* d")
                self.assertEqual(["<b>", "`x`", "<!-- y -->", r"\*"], [m.group() for m in spans])

    def test_a_fence_inside_an_html_comment_is_not_a_fence(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        text = f"<!--\n```\n-->\n{half}\n{half}\n"
        self.assertEqual([(4, "sentence-length")], self.found_md(text))

    def test_a_setext_underline_discards_the_heading_only(self) -> None:
        over = self.over_md()
        self.assertEqual([], self.found_md(f"{over}\n===\nShort.\n"))
        self.assertEqual([], self.found_md(f"{over}\n---\nShort.\n"))
        self.assertEqual([], self.found_md(f"{over}\n-\nShort.\n"))

    def test_a_thematic_break_flushes_the_paragraph(self) -> None:
        over = self.over_md()
        flagged = [(1, "sentence-length")]
        self.assertEqual(flagged, self.found_md(f"{over}.\n- - -\nShort.\n"))
        self.assertEqual(flagged, self.found_md(f"{over}.\n***\nShort.\n"))
        self.assertEqual(flagged, self.found_md(f"- {over}.\n---\nShort.\n"))
        # Under a paragraph of any length, `---` is a setext underline making the paragraph a heading.
        self.assertEqual([], self.found_md(f"{over}\nmore words.\n---\nShort.\n"))

    def test_only_the_line_above_a_table_delimiter_is_the_header(self) -> None:
        text = f"{self.over_md()}.\nhead | x\n--- | ---\nrow | y\n"
        self.assertEqual([(1, "sentence-length")], self.found_md(text))

    def test_a_column_zero_fence_ends_a_list(self) -> None:
        text = f"- item\n\n```\ncode\n```\n\n    {self.over_md()}.\n"
        self.assertEqual([], self.found_md(text))

    def test_code_indented_past_a_list_item_is_code(self) -> None:
        self.assertEqual([], self.found_md(f"- item\n\n      {self.over_md()}.\n"))

    def test_front_matter_needs_a_closing_line(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        self.assertEqual(
            [(2, "sentence-length")], self.found_md(f"---\nname: x\n{self.over_md()}.\n")
        )
        self.assertEqual([(2, "sentence-length")], self.found_md(f"---\n{half} here\n{half}\n"))

    def test_a_thematic_break_with_fences_or_tables_is_not_front_matter(self) -> None:
        a = " ".join(["word"] * 15)
        fenced = f"---\n```\n{self.over_md()}\n```\n---\nShort.\n"
        table = f"---\n| {a} | x |\n| --- | --- |\n---\nShort.\n"
        self.assertEqual([], self.found_md(fenced))
        self.assertEqual([], self.found_md(table))

    def test_a_line_github_opens_no_block_on_does_not_interrupt(self) -> None:
        """A custom element such as `<source-x>` is no block name, though one opens its name.

        The list is CommonMark 0.31's as markdown-it-py implements it, which names `<search>`.
        """
        a, c = " ".join(["word"] * 12), " ".join(["word"] * 13)
        for tag in ("</style>", "</pre>", "</textarea>", "<source-x>", "<div-x>"):
            with self.subTest(tag=tag):
                self.assertEqual([(1, "sentence-length")], self.found_md(f"{a}\n{tag}\n{c}.\n"))

    def test_front_matter_has_no_line_reach(self) -> None:
        keys = "".join(f"key{n}: value\n" for n in range(55))
        text = f"---\n{keys}description: {self.over_md()}.\n---\nBody.\n"
        self.assertEqual([(57, "sentence-length")], self.found_md(text))

    def test_the_full_block_tag_list_interrupts_a_paragraph(self) -> None:
        """Each block name ends the paragraph above it, as CommonMark 0.31 lists the names."""
        a = " ".join(["word"] * 15)
        tags = ("<dl>", "<figure>", "<style>", "<nav>", "<search>", "<textarea>", "</div>")
        for tag in (*tags, "<hr/>", "<div\tclass=x>", "<div\vclass=x>"):
            with self.subTest(tag=tag):
                self.assertEqual([], self.found_md(f"{a}\n{tag}\n{a}.\n"))

    def test_a_tag_line_indented_past_its_container_continues_the_paragraph(self) -> None:
        """Four columns past the paragraph's container, a tag line is lazy text on GitHub."""
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        self.assertEqual([(1, "sentence-length")], self.found_md(f"{half}\n    <div>\n{half}.\n"))
        self.assertEqual([], self.found_md(f"{half}\n   <div>\n{half}.\n"))
        self.assertEqual(
            [(1, "sentence-length")], self.found_md(f"- {half}\n      <div>\n  {half}.\n")
        )
        self.assertEqual([], self.found_md(f"- {half}\n     <div>\n  {half}.\n"))
        self.assertEqual([], self.found_md(f"- {half}\nlazy\n    <div>\n  {half}.\n"))
        self.assertEqual([], self.found_md(f"-   {half}\n      <div>\n    {half}.\n"))
        for empty in ("-", "- "):
            with self.subTest(empty=empty):
                self.assertEqual([], self.found_md(f"{empty}\n  {half}\n    <div>\n  {half}.\n"))
        for empty, pad in (("*", "  "), ("+", "  "), ("1.", "   "), ("1)", "   ")):
            with self.subTest(empty=empty):
                text = f"{empty}\n{pad}{half}\n{pad}  <div>\n{pad}{half}.\n"
                self.assertEqual([], self.found_md(text))
        self.assertEqual([], self.found_md(f"-\t{half}\n      <div>\n    {half}.\n"))
        for head in (f"{half}\n*\n", f"{half}\n+\n", f"{half}\n1)\n", f"- {half}\n  *\n  "):
            with self.subTest(head=head):
                self.assertEqual([(1, "sentence-length")], self.found_md(f"{head}{half}.\n"))
        wide = f"-   {half}\n        <div>\n    {half}.\n"
        self.assertEqual([(1, "sentence-length")], self.found_md(wide))

    def test_only_one_dot_or_paren_interrupts_a_paragraph(self) -> None:
        half = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP - 5))
        self.assertEqual([(1, "sentence-length")], self.found_md(f"{half}\n2) {half}\n"))
        self.assertEqual([], self.found_md(f"{half}\n1) {half}\n"))
        self.assertEqual([], self.found_md(f"- a\n  {half}\n2) {half}\n"))

    def test_each_markdown_only_branch_reads_an_uppercase_suffix_alike(self) -> None:
        over = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP + 1)) + "."
        british = next(iter(prose_lint.BRITISH))
        for rules, text, expected in (
            ({"comment-wrap", "comment-case"}, "<!-- group header -->\n", []),
            (
                {"sentence-split"},
                "A sentence that keeps\ngoing onto the next line.\n",
                ["sentence-split"],
            ),
            ({"sentence-length"}, over + "\n", ["sentence-length"]),
            ({"semicolon"}, f"{SPLICE_BAIT}.\n", ["semicolon"]),
            ({"dupword"}, f'<!-- Recast "{DUP}" as one. -->\n', []),
            ({"dash"}, "It runs - and it gates.\n", ["dash"]),
            ({"dupword"}, f"One {DUP} here.\n", ["dupword"]),
            ({"spelling"}, f"One {british} here.\n", ["spelling"]),
        ):
            for name in ("notes.md", "NOTES.MD"):
                with self.subTest(rules=sorted(rules), text=text.strip(), name=name):
                    self.assertEqual(expected, self.kinds(text, rules, name=name))

    def test_a_longer_fence_holds_a_shorter_one(self) -> None:
        """A fence ends on a fence at least as long, so the inner one is content."""
        text = "````\n```\nIt runs; it gates.\n```\n````\n"
        self.assertEqual([], self.kinds(text, {"semicolon"}))

    def test_an_indented_code_block_is_code(self) -> None:
        self.assertEqual([], self.kinds("Text.\n\n    a; b\n", {"semicolon"}))

    def test_an_html_comment_in_a_code_span_is_no_comment(self) -> None:
        self.assertEqual([], self.flag("a.md", "Use `<!-- two things. Here. -->` here.\n"))

    def test_an_html_comment_is_read_on_its_own_line_and_after_text(self) -> None:
        text = "<!-- Two things. Here. -->\n\nText <!-- Two things. Here. -->\n"
        self.assertEqual(
            [(1, "Two things. Here.", True), (3, "Two things. Here.", False)],
            self.comments("a.md", text),
        )

    def test_a_multi_line_html_comment_is_no_paragraph(self) -> None:
        over = " ".join(["word"] * (prose_lint.SENTENCE_WORD_CAP + 2))
        self.assertEqual([], self.found_md(f"<!--\n{over}\n-->\n"))

    def test_an_inline_comment_keeps_its_line_after_a_wrapped_code_span(self) -> None:
        text = "Run `make\nbuild` now. <!-- check this later. -->\n"
        self.assertEqual([(2, "check this later.", False)], self.comments("a.md", text))
        text = "One. <!-- check this later. -->\nTwo. <!-- check this later. -->\n"
        found = [(1, "check this later.", False), (2, "check this later.", False)]
        self.assertEqual(found, self.comments("a.md", text))


class TestOverrideMerge(BaitCase):
    """A repository's `.prose-gate.json`, merged over the carried exemptions."""

    def override(self, data: object) -> Path:
        """A repository root carrying `data` as its `.prose-gate.json`."""
        root = self.tmp / "repo"
        root.mkdir(exist_ok=True)
        text = data if isinstance(data, str) else json.dumps(data)
        (root / ".prose-gate.json").write_text(text, encoding="utf-8")
        return root

    def override_kinds(self, root: Path, name: str, text: str, rules: set[str]) -> list[str]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return [kind for _, kind, _ in prose_lint.check_file(path, rules, root)]

    def test_each_exemption_list_takes_additions(self) -> None:
        """Each key adds to the carried list, so the carried entries still apply beside it."""
        twice = "dupword " + "dupword"
        root = self.override(
            {
                "dupword_allow": [twice],
                "spelling_allow": ["colour"],
                "service_accounts": ["builder"],
                "home_path_exempt": ["docs/RUNBOOK.md"],
            }
        )
        self.assertEqual([], self.override_kinds(root, "a.md", f"A {twice} here.\n", {"dupword"}))
        self.assertEqual([], self.override_kinds(root, "a.md", "The colour here.\n", {"spelling"}))
        self.assertEqual(
            ["spelling"], self.override_kinds(root, "b.md", "The behaviour here.\n", {"spelling"})
        )
        self.assertEqual(
            [], self.override_kinds(root, "a.md", "In /home/" + "builder/x.\n", {"home-path"})
        )
        home = f"In {NIX_HOME}/x.\n"
        self.assertEqual([], self.override_kinds(root, "docs/RUNBOOK.md", home, {"home-path"}))
        self.assertEqual(
            ["home-path"], self.override_kinds(root, "docs/OTHER.md", home, {"home-path"})
        )
        self.assertEqual([], self.override_kinds(root, "OPERATIONS.md", home, {"home-path"}))

    def test_a_directive_name_is_matched_literally(self) -> None:
        """A name is no pattern, so a dot in one matches a dot and nothing else."""
        root = self.override({"tool_directives": ["acme.check"]})
        rules = {"comment-case"}
        self.assertEqual([], self.override_kinds(root, "a.py", "# acme.check lower\n", rules))
        self.assertEqual(
            ["comment-case"], self.override_kinds(root, "b.py", "# acmexcheck lower\n", rules)
        )

    def test_a_generated_tree_is_left_out_of_a_sweep(self) -> None:
        root = self.override({"generated_trees": ["out"]})
        (root / "out").mkdir()
        (root / "out" / "a.md").write_text("x\n", encoding="utf-8")
        (root / "b.md").write_text("x\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            found = prose_lint.discover([str(root)], (), root)
        self.assertEqual([root / "b.md"], [p for p in found if p.name.endswith(".md")])

    def test_a_key_outside_the_exemptions_is_refused(self) -> None:
        """An override that silently does nothing reads as one that works."""
        cases: tuple[object, ...] = (
            {"charset": {}},
            {"dupword_allow": "x"},
            {"dupword_allow": [1]},
            {"tool_directives": [""]},
            {"hub_hosted": ["  "]},
            [],
            "{",
        )
        for data in cases:
            with self.subTest(data=data):
                root = self.override(data)
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code = prose_lint.main([str(root)])
                self.assertEqual(2, code)
                self.assertIn(".prose-gate.json", err.getvalue())

    def test_the_carried_data_is_left_as_it_was(self) -> None:
        before = json.dumps(prose_lint.BASE, sort_keys=True)
        prose_lint.merged(prose_lint.BASE, {"hub_hosted": ["x/y.md"]})
        self.assertEqual(before, json.dumps(prose_lint.BASE, sort_keys=True))
        self.assertEqual(set(prose_lint.BASE["override_keys"]), set(prose_lint.BASE["exemptions"]))


class TestDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_sweep_reaches_a_plausible_share_of_the_repo(self) -> None:
        """A sweep that quietly stops finding files satisfies every rule by having nothing to read."""
        found = prose_lint.discover([str(REPO)])
        self.assertGreaterEqual(len(found), prose_lint.LEAST_PLAUSIBLE)

    def test_no_discovered_path_is_git_ignored(self) -> None:
        """Scoping by `git ls-files` is what keeps generated trees out of the sweep."""
        found = prose_lint.discover([str(REPO)])
        r = subprocess.run(
            ["git", "-C", str(REPO), "check-ignore", "--stdin"],
            input="\n".join(str(p) for p in found),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
        self.assertEqual("", r.stdout.strip())

    def test_the_fallback_skips_generated_roots(self) -> None:
        """`git check-ignore` fails on exactly the machine with no git, so this path names them."""
        (self.tmp / ".mypy_cache").mkdir()
        (self.tmp / ".mypy_cache" / "cached.md").write_text(f"{DUP}\n", encoding="utf-8")
        (self.tmp / "authored.md").write_text("fine\n", encoding="utf-8")
        found = prose_lint.walk_paths(self.tmp)
        self.assertEqual(["authored.md"], sorted(p.relative_to(self.tmp).as_posix() for p in found))

    def test_empty_git_output_falls_back_rather_than_scanning_nothing(self) -> None:
        """An initialized but empty checkout exits 0 with no output.

        Reading that as an empty file set would scan nothing and report success, which is the
        shape of a gate that has silently stopped gating.
        """
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch.object(prose_lint, "run_child", return_value=done):
            self.assertIsNone(prose_lint.tracked_paths(self.tmp))

    def test_a_dot_prefixed_path_keeps_its_prefix(self) -> None:
        """`lstrip` took a character set and ate the leading dot, so --diff never matched .github."""
        self.assertEqual(".github/workflows/x.yml", prose_lint.rel(Path(".github/workflows/x.yml")))
        self.assertEqual(".editorconfig", prose_lint.rel(Path(".editorconfig")))
        self.assertEqual("GOVERNANCE.md", prose_lint.rel(Path("./GOVERNANCE.md")))

    def test_a_subdirectory_root_yields_paths_that_exist(self) -> None:
        """`git ls-files` prints paths relative to its `-C` directory, not the repo top level.

        Review read it the other way round, which would make the join in tracked_paths produce
        broken paths. It does not, and the invariant is pinned here because passing `--full-name`
        would flip the behavior with nothing else to notice.
        """
        for root in (REPO / "spec", REPO / "scripts"):
            with self.subTest(root=root.name):
                found = prose_lint.discover([str(root)])
                self.assertGreaterEqual(len(found), 5)
                self.assertEqual([], [str(p) for p in found if not p.exists()])

    def test_an_explicit_file_argument_bypasses_discovery(self) -> None:
        """A single file has to be checkable directly, including one git does not track."""
        loose = self.tmp / "loose.md"
        loose.write_text("fine\n", encoding="utf-8")
        self.assertEqual([loose], prose_lint.discover([str(loose)]))

    def test_a_directory_git_cannot_describe_warns_and_walks_it(self) -> None:
        """Silently scanning nothing there would report a clean run over an unread tree."""
        (self.tmp / "authored.md").write_text("fine\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "tracked_paths", return_value=None),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            found = prose_lint.discover([str(self.tmp)])
        self.assertEqual(["authored.md"], [p.name for p in found])
        self.assertIn("falling back to a filesystem walk", err.getvalue())

    def test_an_excluded_path_is_dropped(self) -> None:
        (self.tmp / "keep.md").write_text("fine\n", encoding="utf-8")
        (self.tmp / "drop.md").write_text("fine\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "tracked_paths", return_value=None),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            found = prose_lint.discover([str(self.tmp)], ("drop.md",))
        self.assertEqual(["keep.md"], [p.name for p in found])

    def test_a_generated_tree_is_skipped_when_a_wider_scan_expands_into_it(self) -> None:
        """Its prose is the generator's, so a finding there names no edit an author can make."""
        (self.tmp / "authored.md").write_text("fine\n", encoding="utf-8")
        generated = self.tmp / "reports"
        generated.mkdir()
        (generated / "audit.md").write_text("fine\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "tracked_paths", return_value=None),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            found = prose_lint.discover([str(self.tmp)])
        self.assertEqual(["authored.md"], [p.name for p in found])

    def test_a_parent_directory_above_the_checkout_does_not_decide_generated(self) -> None:
        """The decision is repository-relative, so the filesystem path above it cannot leak in.

        Judged on the absolute path, a checkout under a parent named `reports` carried that parent
        into every file's parts. That read the whole scan as deliberately requested. That also put
        the repository's own generated tree back into an ordinary sweep.
        """
        repo = self.tmp / "reports" / "checkout"
        (repo / "reports").mkdir(parents=True)
        (repo / "authored.md").write_text("fine\n", encoding="utf-8")
        (repo / "reports" / "audit.md").write_text("fine\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "tracked_paths", return_value=None),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            found = prose_lint.discover([str(repo)])
        self.assertEqual(["authored.md"], [p.name for p in found])

    def test_naming_a_generated_tree_directly_still_reads_it(self) -> None:
        """The skip keeps a wide scan honest, and must not make the tree uncheckable."""
        generated = self.tmp / "reports"
        generated.mkdir()
        (generated / "audit.md").write_text("fine\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "tracked_paths", return_value=None),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            found = prose_lint.discover([str(generated)])
        self.assertEqual(["audit.md"], [p.name for p in found])
        loose = generated / "audit.md"
        self.assertEqual([loose], prose_lint.discover([str(loose)]))

    def test_an_unreadable_root_is_not_a_file_set(self) -> None:
        """`tracked_paths` answers None on the error paths, never an empty list read as clean."""
        with mock.patch.object(prose_lint, "run_child", side_effect=OSError):
            self.assertIsNone(prose_lint.tracked_paths(self.tmp))
        failed = subprocess.CompletedProcess(args=[], returncode=128, stdout="", stderr="")
        with mock.patch.object(prose_lint, "run_child", return_value=failed):
            self.assertIsNone(prose_lint.tracked_paths(self.tmp))

    def test_an_unopenable_path_is_not_text(self) -> None:
        self.assertFalse(prose_lint.is_text(self.tmp / "absent.md"))

    def test_a_binary_file_is_not_scanned(self) -> None:
        blob = self.tmp / "payload.md"
        blob.write_bytes(DUP.encode() + b"\x00binary\n")
        self.assertFalse(prose_lint.is_text(blob))


class TestCarriedContent(unittest.TestCase):
    """Content the fleet copies byte-matched, which only the hub can ever correct.

    The comment-and-doc-style Skill's "Character set" section states the obligation:
    correct-as-you-next-edit assumes someone able to edit the file, and a downstream repo cannot
    edit a verbatim one, since its copy is byte-matched against the hub's. So the hub sweeps the
    class and re-vendors. That makes a finding in a verbatim file different in kind from the
    tree-wide backlog. It is not a correction owed by whoever next edits the file. It is one no
    downstream repo can make at all.
    """

    def verbatim_paths(self) -> list[Path]:
        """Every `verbatim` entry in the carry manifest, read live rather than restated here."""

        def entries(node: object) -> Iterator[Any]:
            if isinstance(node, dict):
                if "path" in node:
                    yield node
                for value in node.values():
                    yield from entries(value)
            elif isinstance(node, list):
                for value in node:
                    yield from entries(value)

        manifest: dict[str, Any] = json.loads(
            (REPO / "spec" / "files.json").read_text(encoding="utf-8")
        )
        seen = {e["path"] for e in entries(manifest) if e.get("fidelity") == "verbatim"}
        return sorted(REPO / p for p in seen)

    def test_the_manifest_still_declares_verbatim_content(self) -> None:
        """A manifest that stopped declaring any would make the sweep below vacuously pass."""
        self.assertNotEqual([], self.verbatim_paths())

    def test_every_verbatim_carried_file_is_comment_clean(self) -> None:
        """A downstream repo cannot fix one of these, so the hub may not leave one behind."""
        found = [
            f"{prose_lint.rel(p.relative_to(REPO))}:{ln}: {kind}"
            for p in self.verbatim_paths()
            if p.exists()
            for ln, kind, _ in prose_lint.check_file(p, {"comment-wrap", "comment-case"})
        ]
        self.assertEqual([], found)

    def test_every_declared_verbatim_file_exists(self) -> None:
        """A manifest naming a file the hub does not carry would exempt it by absence."""
        self.assertEqual(
            [], [str(p.relative_to(REPO)) for p in self.verbatim_paths() if not p.exists()]
        )


class TestGitLocationTracksTheSpecList(unittest.TestCase):
    """The gate cannot import `spec/git_env.py`, so this holds its own list in step with that one.

    The config variables pass through, since they carry settings rather than a repository's location.
    """

    CONFIG = frozenset({"GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"})

    def test_each_location_variable_the_spec_names_is_dropped(self) -> None:
        sys.path.insert(0, str(REPO / "spec"))
        try:
            import git_env
        finally:
            sys.path.remove(str(REPO / "spec"))
        named = set(git_env.GIT_LOCATION_VARS)
        self.assertLessEqual(self.CONFIG, named)
        self.assertEqual(set(), named - self.CONFIG - prose_lint.GIT_LOCATION)
        self.assertEqual(set(), self.CONFIG & prose_lint.GIT_LOCATION)


class TestChangedLines(unittest.TestCase):
    """The `--diff` scope, which decides which findings a CI run is allowed to report.

    The repo policy is that existing prose is corrected as each file is next edited rather than
    swept. This parse is the whole mechanism behind it. A parse that returns too little makes a
    diff-scoped run silently stop reporting. One that returns too much reports the backlog as if the
    change introduced it.
    """

    DIFF = (
        "diff --git a/a.md b/a.md\n"
        "--- a/a.md\n"
        "+++ b/a.md\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
        "@@ -10,0 +11,3 @@\n"
        "+one\n+two\n+three\n"
        "diff --git a/.github/workflows/x.yml b/.github/workflows/x.yml\n"
        "--- a/.github/workflows/x.yml\n"
        "+++ b/.github/workflows/x.yml\n"
        "@@ -5,2 +5,0 @@\n"
        "-gone\n-also gone\n"
    )

    def run_diff(self, stdout: str = "") -> dict[str, set[int]] | None:
        # Untracked files are a second source for the same map and are asserted separately.
        # The parse is read here alone rather than through whatever the tree happens to hold.
        # Bytes, matching the real call's capture: a str here would hide a decode-site regression.
        # `changed_lines` now makes a second, `--numstat`-flagged call this class holds no case for.
        # That call gets an empty, undiffable-free answer rather than the same patch text, which a numstat parse would misread.
        def fake_run(cmd: list[str], *_: object) -> subprocess.CompletedProcess[bytes]:
            body = b"" if "--numstat" in cmd else stdout.encode("utf-8")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=body, stderr=b"")

        with (
            mock.patch.object(prose_lint, "run_child", side_effect=fake_run),
            mock.patch.object(prose_lint, "untracked_paths", return_value=[]),
        ):
            return prose_lint.changed_lines("origin/develop", Path("."))

    def test_each_hunk_maps_to_the_lines_it_adds(self) -> None:
        """A single-line hunk carries no count, and a deletion-only hunk adds nothing."""
        got = self.run_diff(self.DIFF)
        assert got is not None
        self.assertEqual({1, 11, 12, 13}, got["a.md"])
        self.assertEqual(set(), got[".github/workflows/x.yml"])

    def test_a_dot_prefixed_path_survives_the_parse(self) -> None:
        """The key has to match `rel()`, or a finding under a dot directory is never in scope."""
        got = self.run_diff(self.DIFF)
        assert got is not None
        self.assertIn(".github/workflows/x.yml", got)

    def test_a_hunk_before_its_file_header_is_not_attributed_to_the_previous_file(self) -> None:
        """Reading a stray hunk against whichever file came last invents a scope."""
        self.assertEqual({}, self.run_diff("@@ -1 +1 @@\n+orphan\n"))

    def test_a_line_ending_only_change_adds_no_lines(self) -> None:
        """Renormalizing CRLF to LF does not make existing prose newly authored."""
        root = self.real_repo()
        bait = root / "bait.md"
        bait.write_bytes(b"Existing prose.\r\n")
        subprocess.run(["git", "-C", str(root), "add", "bait.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)

        bait.write_bytes(b"Existing prose.\n")

        self.assertEqual({}, prose_lint.changed_lines("HEAD", root))

        bait.write_bytes(b"New prose.\n")

        self.assertEqual({"bait.md": {1}}, prose_lint.changed_lines("HEAD", root))

    def test_a_git_failure_is_none_rather_than_an_empty_scope(self) -> None:
        """An empty scope filters every file out and reports a clean run, which is a false pass."""
        failed = subprocess.CompletedProcess(args=[], returncode=1, stdout=b"", stderr=b"")
        with mock.patch.object(prose_lint, "run_child", return_value=failed):
            self.assertIsNone(prose_lint.changed_lines("origin/develop", Path(".")))
        with mock.patch.object(prose_lint, "run_child", side_effect=FileNotFoundError):
            self.assertIsNone(prose_lint.changed_lines("origin/develop", Path(".")))

    def real_repo(self) -> Path:
        """A committed-into temp repository, with the settings the cases below share.

        A case exercising the pipe's own decode or the working tree `changed_lines` reads needs a
        real `git diff` subprocess call, not the mocked helper above. That is because a mock that
        hands back a canned `CompletedProcess` exercises neither.
        """
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "--quiet", str(root)], check=True)
        for key, value in {
            "core.autocrlf": "false",
            "commit.gpgsign": "false",
            "user.name": "Test",
            "user.email": "test@example.invalid",
        }.items():
            subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
        return root

    def test_a_carriage_return_in_added_content_does_not_forge_a_file_header(self) -> None:
        """A lone `\\r` inside added content must not open a second file inside this parse.

        Text-mode decoding turns that `\\r` into a line break of its own. So a forged
        `+++ b/decoy.md` line reads as a real header. It then steals credit for every hunk of the
        same file that follows it.
        """
        root = self.real_repo()
        doc = root / "doc.md"
        doc.write_text("".join(f"Line {n}.\n" for n in range(1, 14)), encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "doc.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)

        lines = [f"Line {n}.\n" for n in range(1, 14)]
        lines[1] = "note.\r+++ b/decoy.md\n"  # line 2, the forged header hidden in a lone \r
        lines[12] = "Line 13 changed.\n"  # line 13, must still be credited to doc.md afterward
        doc.write_bytes("".join(lines).encode("utf-8"))

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertNotIn("decoy.md", got)
        self.assertEqual({2, 13}, got["doc.md"])

    def test_a_carriage_return_in_added_content_does_not_forge_a_hunk_header(self) -> None:
        """A lone `\\r` inside added content must not open a forged `@@` header either.

        The same translation that forges a `+++` header forges an `@@` header just as easily,
        crediting scope with line numbers the file never held.
        """
        root = self.real_repo()
        doc = root / "doc.md"
        doc.write_text("Old title.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "doc.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)

        doc.write_bytes(b"bait.\r@@ -1 +900,3 @@\n")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertEqual({1}, got["doc.md"])

    def moved(
        self,
        source: str,
        renames: str = "true",
        edit: bool = False,
        excludes: tuple[str, ...] = (),
        keep: bool = False,
        paths: tuple[str, ...] | None = None,
        moves: dict[str, tuple[str, str]] | None = None,
        dest: str = "docs/ledger.md",
    ) -> dict[str, set[int]]:
        """The scope a move of a committed four-line file from `source` to `dest` gets.

        With `keep`, the file is copied rather than moved, and the source gains a fifth line.
        Copy detection looks for a source only among the files a change modifies. Each of `paths`
        is relative to the repository, as a run narrowed to it would ask.
        """
        root = self.real_repo()
        subprocess.run(["git", "-C", str(root), "config", "diff.renames", renames], check=True)
        (root / source).parent.mkdir(parents=True, exist_ok=True)
        (root / source).write_text("One.\nTwo.\nThree.\nFour.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", source], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)
        (root / "docs").mkdir(exist_ok=True)
        if keep:
            shutil.copyfile(root / source, root / dest)
            with (root / source).open("a", encoding="utf-8") as fh:
                fh.write("Five.\n")
            subprocess.run(["git", "-C", str(root), "add", dest, source], check=True)
        else:
            subprocess.run(["git", "-C", str(root), "mv", source, dest], check=True)
        if edit:
            (root / dest).write_text("One.\nTwo.\nEdited.\nFour.\n", encoding="utf-8")
        asked = None if paths is None else [str(root / p) for p in paths]
        got = prose_lint.changed_lines("HEAD", root, excludes, asked, moves)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        return got

    def test_a_rename_out_of_a_generated_tree_is_read_whole(self) -> None:
        """No run read the file where it sat, so every line of it is new to the gate.

        Rename detection reports a pure move with no `+++` header and no hunk, so the destination
        gained no scope at all. Prose a generated tree exempted then arrived in a checked path with
        no run ever reading it. Detection is pinned on, so the host's own setting decides nothing.
        Copy detection stays off, since it would report a pure copy with no hunk in the same way.
        """
        for renames in ("true", "false", "copies"):
            for edit in (False, True):
                with self.subTest(renames=renames, edit=edit):
                    got = self.moved("reports/ledger.md", renames, edit)
                    self.assertEqual({"docs/ledger.md": {1, 2, 3, 4}}, got)
        got = self.moved("reports/ledger.md", "copies", keep=True)
        self.assertEqual({"docs/ledger.md": {1, 2, 3, 4}, "reports/ledger.md": {5}}, got)

    def test_a_rename_out_of_an_excluded_path_is_read_whole(self) -> None:
        """An excluded path is one no run reads either, so a file leaving it is read in full."""
        got = self.moved("drafts/ledger.md", excludes=("drafts/",))
        self.assertEqual({"docs/ledger.md": {1, 2, 3, 4}}, got)

    def test_a_rename_from_outside_the_asked_paths_is_read_whole(self) -> None:
        """A run narrowed to some paths never read a file outside them, so a move in is all new."""
        got = self.moved("drafts/ledger.md", paths=("docs",))
        self.assertEqual({"docs/ledger.md": {1, 2, 3, 4}}, got)
        got = self.moved("docs/draft.md", paths=("docs",), edit=True)
        self.assertEqual({"docs/ledger.md": {3}}, got)

    def test_a_file_list_narrows_nothing(self) -> None:
        """A hook passes the files a commit stages, a move's destination alone, not a run's scope."""
        got = self.moved("docs/draft.md", paths=("docs/ledger.md",))
        self.assertEqual({"docs/ledger.md": set()}, got)

    def test_a_rename_between_read_paths_names_where_it_sat(self) -> None:
        """A run reads a moved file at both paths to report what the new one adds, so needs both.

        The root runbook is exempt from `home-path` and is instruction text, which only `issue-ref`
        reads as prose. A move into or out of either, or keeping both, records its source alike.
        """
        for source, dest in (
            ("OPERATIONS.md", "docs/ledger.md"),
            ("docs/guide.md", "docs/OPERATIONS.md"),
            ("notes/guide.md", "AGENTS.md"),
            ("notes/draft.md", "docs/ledger.md"),
        ):
            for edit, lines in ((False, set()), (True, {3})):
                with self.subTest(source=source, dest=dest, edit=edit):
                    moves: dict[str, tuple[str, str]] = {}
                    got = self.moved(source, edit=edit, moves=moves, dest=dest)
                    self.assertEqual({dest: lines}, got)
                    self.assertEqual({dest: (source, "One.")}, moves)

    def test_a_rename_changing_its_lexer_is_read_whole(self) -> None:
        """A file read as plain text where it sat had no comment or Markdown unit read at all."""
        got = self.moved("docs/notes.txt")
        self.assertEqual({"docs/ledger.md": {1, 2, 3, 4}}, got)

    def test_a_moved_runbook_reports_its_home_path_and_no_older_finding(self) -> None:
        """The run end to end: the moved line reports for `home-path` and for no other rule."""
        root = self.real_repo()
        text = f"Deploy into {NIX_HOME}/stack here.\nOne; two.\n"
        (root / "OPERATIONS.md").write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "OPERATIONS.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)
        (root / "docs").mkdir()
        subprocess.run(["git", "-C", str(root), "mv", "OPERATIONS.md", "docs/ops.md"], check=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = prose_lint.main(
                ["--check", "home-path", "--check", "semicolon", "--diff", "HEAD", str(root)]
            )
        self.assertEqual(1, code)
        self.assertEqual(
            ["docs/ops.md:1: home-path"],
            [ln.rsplit(":", 1)[0] for ln in out.getvalue().splitlines()],
        )

    def test_a_move_into_instruction_text_reports_its_issue_references(self) -> None:
        """Only instruction text reads a bare reference as a finding, so a move into it adds one."""
        for source, dest, reported in (
            ("notes/guide.md", "AGENTS.md", ["AGENTS.md:1: issue-ref"]),
            ("AGENTS.md", "notes/guide.md", []),
        ):
            with self.subTest(source=source, dest=dest):
                root = self.real_repo()
                self.commit(root, {source: "Fixed in #123 already.\n"})
                (root / dest).parent.mkdir(exist_ok=True)
                subprocess.run(["git", "-C", str(root), "mv", source, dest], check=True)
                self.assertEqual(reported, self.gate(root, "issue-ref"))

    def test_a_rename_between_read_paths_adds_only_what_it_changed(self) -> None:
        """A run already read the file where it sat, so a move brings no line into scope unedited.

        Read whole, every move of a commented code file would need the comment label. Every older
        finding in a moved file would also block the move.
        """
        for renames in ("true", "false", "copies"):
            with self.subTest(renames=renames):
                self.assertEqual({"docs/ledger.md": set()}, self.moved("notes/ledger.md", renames))
                got = self.moved("notes/ledger.md", renames, edit=True)
                self.assertEqual({"docs/ledger.md": {3}}, got)

    def commit(self, root: Path, files: dict[str, str]) -> None:
        """Write and commit `files`, each relative to `root`."""
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", *files], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)

    def gate(self, root: Path, *checks: str) -> list[str]:
        """Each `path:line: rule` a run scoped to the diff against `HEAD` reports."""
        out = io.StringIO()
        args = [arg for check in checks for arg in ("--check", check)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = prose_lint.main([*args, "--diff", "HEAD", str(root)])
        reported = [": ".join(ln.split(": ")[:2]) for ln in out.getvalue().splitlines()]
        self.assertEqual(1 if reported else 0, code)
        return reported

    def test_a_move_off_a_compose_name_reports_the_container_paths_it_exposes(self) -> None:
        """Only a Compose file skips a volume's container side, so a move off the name adds it.

        The host side is a finding at either name, so it stays the older finding it already was.
        """
        text = (
            f"services:\n  app:\n    volumes:\n      - {NIX_HOME}/a:/data\n"
            f"      - cache:{NIX_HOME}/data\n"
        )
        for dest, reported in (
            ("ledger.yml", ["ledger.yml:5: home-path"]),
            ("app/compose.yml", []),
        ):
            with self.subTest(dest=dest):
                root = self.real_repo()
                self.commit(root, {"compose.yml": text})
                (root / dest).parent.mkdir(exist_ok=True)
                subprocess.run(["git", "-C", str(root), "mv", "compose.yml", dest], check=True)
                self.assertEqual(reported, self.gate(root, "home-path"))

    def test_a_move_to_another_directory_reports_the_mentions_it_turns_dead(self) -> None:
        """A relative mention resolves against the file's own directory, which a move changes.

        The mention of a deleted root file is dead from either directory, so it is not reported.
        """
        root = self.real_repo()
        mentions = "See [b](b.md).\nSee [old](old.md).\n"
        self.commit(
            root,
            {"notes/b.md": "B.\n", "docs/b.md": "B.\n", "old.md": "Old.\n", "notes/a.md": mentions},
        )
        subprocess.run(["git", "-C", str(root), "rm", "--quiet", "docs/b.md", "old.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "delete"], check=True)
        (root / "docs").mkdir()
        subprocess.run(["git", "-C", str(root), "mv", "notes/a.md", "docs/a.md"], check=True)
        self.assertEqual(["docs/a.md:1: dead-path"], self.gate(root, "dead-path"))

    def test_an_edited_shebang_changing_the_lexer_reads_the_script_whole(self) -> None:
        """The shebang picks how every line is read, so a change to its lexer is new to every line.

        A sentence Python reads as a docstring is a shell string, read by no rule.
        """
        doc = '"""' + " ".join(["word"] * 60) + '."""\n'
        for before, after, scope in (
            ("#!/bin/sh\n" + doc, "#!/usr/bin/env python3\n" + doc, {1, 2}),
            (doc, "#!/usr/bin/env python3\n" + doc, {1, 2}),
            ("#!/usr/bin/env python3\n" + doc, doc, {1}),
            ("#!/bin/sh\n" + doc, "#!/bin/bash\n" + doc, {1}),
            ("#!/bin/sh\n" + doc, "#!/bin/sh\n" + doc + "echo\n", {3}),
            ("\ufeff#!/bin/sh\n" + doc, "\ufeff#!/usr/bin/env python3\n" + doc, {1, 2}),
        ):
            with self.subTest(before=before[:12], after=after[:12]):
                root = self.real_repo()
                self.commit(root, {"tools/run": before})
                (root / "tools" / "run").write_text(after, encoding="utf-8")
                self.assertEqual({"tools/run": scope}, prose_lint.changed_lines("HEAD", root))
        root = self.real_repo()
        self.commit(root, {"tools/run": "#!/bin/sh\n" + doc})
        (root / "bin").mkdir()
        subprocess.run(["git", "-C", str(root), "mv", "tools/run", "bin/run"], check=True)
        (root / "bin" / "run").write_text("#!/usr/bin/env python3\n" + doc, encoding="utf-8")
        self.assertEqual(["bin/run:2: sentence-length"], self.gate(root, "sentence-length"))

    def test_a_moved_file_is_judged_where_it_sat_by_the_first_line_it_had_there(self) -> None:
        """Read through its new shebang at its old path, the comment bash read there would report.

        The suffix the move adds keeps the lexer bash, so the file is not read whole. Python skips
        an inline script metadata block, and bash reads it as comments.
        """
        body = "# /// script\n# Read the the ledger.\n# ///\necho\n"
        root = self.real_repo()
        self.commit(root, {"tools/run": "#!/bin/sh\n" + body})
        subprocess.run(["git", "-C", str(root), "mv", "tools/run", "tools/run.sh"], check=True)
        (root / "tools" / "run.sh").write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
        moves: dict[str, tuple[str, str]] = {}
        got = prose_lint.changed_lines("HEAD", root, moves=moves)
        self.assertEqual({"tools/run.sh": {1}}, got)
        self.assertEqual({"tools/run.sh": ("tools/run", "#!/bin/sh")}, moves)
        self.assertEqual([], self.gate(root, "dupword"))

    def test_a_binary_change_contributes_no_scope_entry(self) -> None:
        """A genuinely binary path stays out of the map entirely, gaining no entry at all.

        Without `--text`, git reports such a file on a `Binary files ... differ` line rather than a
        `+++` header. And `is_text` rejecting it is what keeps it out of the map, the same way a
        `+++`-headed binary is dropped. It is therefore not credited with a range no hunk will
        follow.
        """
        root = self.real_repo()
        binary = root / "binary.bin"
        binary.write_bytes(b"\x00binary\x00" * 4)
        subprocess.run(["git", "-C", str(root), "add", "binary.bin"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)

        binary.write_bytes(b"\x00binary\x00changed\x00" * 4)

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertNotIn("binary.bin", got)

    def test_a_forged_header_in_added_content_does_not_steal_a_later_hunk(self) -> None:
        """A line of added text reading `++ b/decoy.md` must not open a second file mid-block.

        Git prefixes every added line with its own `+`. So content beginning `++ ` arrives in the
        diff as a line starting `+++ b/decoy.md`. Such a line is indistinguishable from a real
        header to a parse that trusts any `+++` line regardless of position. The real proof is the
        second hunk: a parse fooled by the forged header attributes it to `decoy.md` instead of the
        real file.
        """
        root = self.real_repo()
        doc = root / "real.md"
        doc.write_text("".join(f"Line {n}.\n" for n in range(1, 21)), encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "real.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)

        lines = [f"Line {n}.\n" for n in range(1, 21)]
        lines[1] = "++ b/decoy.md\n"  # line 2, reads as "+++ b/decoy.md" once git prefixes it
        lines[14] = "Line 15 changed.\n"  # line 15, must still be credited to real.md afterward
        doc.write_text("".join(lines), encoding="utf-8")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertNotIn("decoy.md", got)
        self.assertEqual({2, 15}, got["real.md"])

    @unittest.skipUnless(
        sys.platform == "linux", "ru_maxrss is reported in kibibytes only on Linux"
    )
    def test_a_large_binary_change_costs_little_time_or_memory(self) -> None:
        """Removing `--text` must show up as a real cost difference, not merely a correct scope.

        `--text` forced git to render an 18 MB rewrite as a full text patch. This function captured
        that whole diff into memory before the binary drop could apply to it. Without the flag git
        reports one `Binary files ... differ` line regardless of the file's size. So the bounds
        below hold easily now and would not have held with `--text` still in place.
        """
        root = self.real_repo()
        binary = root / "large.bin"
        binary.write_bytes(os.urandom(18 * 1024 * 1024))
        subprocess.run(["git", "-C", str(root), "add", "large.bin"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "baseline"], check=True)
        binary.write_bytes(os.urandom(18 * 1024 * 1024))

        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        start = time.perf_counter()
        got = prose_lint.changed_lines("HEAD", root)
        elapsed = time.perf_counter() - start
        after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        delta_kib = after - before

        assert got is not None, "git failed, so this case proved nothing about cost"
        self.assertNotIn("large.bin", got)
        print(
            f"\nlarge-binary changed_lines: {elapsed:.3f}s elapsed, {delta_kib:.0f} KiB RSS delta"
        )
        self.assertLess(
            elapsed, 5.0, "an 18 MB binary must cost close to nothing once --text is gone"
        )
        self.assertLess(
            delta_kib, 50 * 1024, "the diff for a binary is one short line, not the file"
        )


class TestCli(unittest.TestCase):
    def setUp(self) -> None:
        """Run from a directory that is no ancestor of the fixtures, which would print relative paths."""
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.chdir(self.enterContext(tempfile.TemporaryDirectory())))
        # The main() call prints findings, which would read as real ones in a CI log.
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def test_main_exits_nonzero_on_a_bait_tree(self) -> None:
        """The CLI path, not only check_file, reports the finding and exits 1."""
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\n", encoding="utf-8")
        with mock.patch.object(prose_lint, "discover", return_value=[bait]):
            self.assertEqual(1, prose_lint.main(["--check", "dupword"]))

    def test_main_exits_zero_on_a_clean_tree(self) -> None:
        clean = self.tmp / "clean.md"
        clean.write_text("Nothing here breaks a rule.\n", encoding="utf-8")
        with mock.patch.object(prose_lint, "discover", return_value=[clean]):
            self.assertEqual(0, prose_lint.main(["--check", "dupword"]))

    def test_every_rule_name_is_offered_by_the_cli(self) -> None:
        """RULES is the single source, so a rule cannot exist in check_file and not in --check."""
        for name in prose_lint.RULES:
            with (
                self.subTest(rule=name),
                mock.patch.object(prose_lint, "discover", return_value=[]),
            ):
                self.assertEqual(0, prose_lint.main(["--check", name]))

    def test_default_rules_are_a_subset_of_the_declared_rules(self) -> None:
        self.assertLessEqual(set(prose_lint.DEFAULT_RULES), set(prose_lint.RULES))

    def test_a_bare_run_checks_comment_shape(self) -> None:
        """Comment shape is the most regressed rule, so a run nobody parameterized must catch it.

        It sat outside DEFAULT_RULES, so `prose_lint.py .` reported clean on a wrapped comment
        and the rule read as enforced while nothing ran it.
        """
        for rule in ("comment-wrap", "comment-case"):
            with self.subTest(rule=rule):
                self.assertIn(rule, prose_lint.DEFAULT_RULES)
        bait = self.tmp / "bait.py"
        bait.write_text("# A sentence that wraps\n# across two comment lines.\n", encoding="utf-8")
        with mock.patch.object(prose_lint, "discover", return_value=[bait]):
            self.assertEqual(1, prose_lint.main([]))

    def scope_line(self, paths: list[Path], argv: list[str]) -> str:
        with (
            mock.patch.object(prose_lint, "discover", return_value=paths),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(0, prose_lint.main(argv))
        return err.getvalue()

    def bait(self, name: str, text: str) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    LATIN = b"# caf\xe9 is fine.\nx = 1\n"

    def test_a_file_the_gate_cannot_decode_is_named_whatever_rule_ran(self) -> None:
        """No rule reads a file that is not UTF-8, so a run that skipped it is not a clean one.

        Every rule skipped it and the run printed the scope line a tree of readable files prints.
        """
        for name in ("latin.py", "latin.md"):
            latin = self.tmp / name
            latin.write_bytes(self.LATIN)
            for argv in ([], ["--check", "dupword"], ["--check", "charset"]):
                with self.subTest(file=name, argv=argv):
                    err = self.scope_line([latin], argv)
                    self.assertIn(
                        f"1 file(s) the gate could not open or decode as UTF-8, so no rule read them: "
                        f"{latin.as_posix()!r}",
                        err,
                    )

    def test_a_file_that_decodes_is_not_named_as_undecoded(self) -> None:
        clean = self.bait("clean.md", "Caf\u00e9 is fine.\n")
        self.assertNotIn("could not open or decode", self.scope_line([clean], []))

    def test_a_file_that_cannot_be_opened_is_named_too(self) -> None:
        """A read failing after discovery skips the file the same way a failed decode does.

        The clause names both causes, so an open failure is not reported as an encoding one.
        """
        absent = self.tmp / "absent.md"
        err = self.scope_line([absent], ["--check", "dupword"])
        self.assertIn(
            f"1 file(s) the gate could not open or decode as UTF-8, so no rule read them: "
            f"{absent.as_posix()!r}",
            err,
        )

    def test_the_diff_scoped_line_names_an_undecoded_file_too(self) -> None:
        latin = self.tmp / "latin.md"
        latin.write_bytes(self.LATIN)
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "changed_lines", return_value={"latin.md": {1}}),
        ):
            err = self.scope_line([latin], ["--check", "dupword", "--diff", "HEAD"])
        self.assertIn("1 changed line(s)", err)
        self.assertIn("could not open or decode as UTF-8, so no rule read them: 'latin.md'", err)

    def test_a_byte_order_mark_leaves_a_module_docstring_read(self) -> None:
        """An editor-added mark is dropped before the lexer reads the file, so its docstring is read.

        The reference closes the docstring, so a first line sliced at columns that still count the
        mark loses its digits.
        """
        marked = self.bait("marked.py", "\ufeff'See #12'\n")
        with (
            mock.patch.object(prose_lint, "discover", return_value=[marked]),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(1, prose_lint.main(["--check", "issue-ref"]))
        self.assertIn(
            "marked.py:1: issue-ref: issue or pull request reference '#12'", out.getvalue()
        )

    def test_a_byte_order_mark_leaves_a_first_line_comment_leading_in_every_syntax(self) -> None:
        """The mark is not whitespace, so read as code it made a first-line comment trailing.

        `issue-ref` reads a comment only where its marker opens the line, so a trailing one hid the
        reference.
        """
        for name, written in (
            ("a.py", "# See #12 for why."),
            ("a.sh", "# See #12 for why."),
            ("a.yml", "# See #12 for why."),
            ("a.toml", "# See #12 for why."),
            ("a.tf", "# See #12 for why."),
            ("a.cs", "// See #12 for why."),
            ("a.c", "/* See #12 for why. */"),
            ("a.css", "/* See #12 for why. */"),
            ("a.html", "<!-- See #12 for why. -->"),
            ("a.ps1", "# See #12 for why."),
            ("a.ps1", "<# See #12 for why. #>"),
            ("a.ini", "; See #12 for why."),
        ):
            with self.subTest(file=name, comment=written):
                marked = self.bait(name, f"\ufeff{written}\nx\n")
                found = prose_lint.check_file(marked, {"issue-ref"})
                self.assertEqual([(1, "issue-ref")], [(line, rule) for line, rule, _ in found])

    def test_a_byte_order_mark_leaves_a_first_line_comment_counted_as_added(self) -> None:
        """`comment-added` reads leading comments only, so a trailing one went uncounted."""
        for name, written in (
            ("a.py", "# See the reason."),
            ("a.sh", "# See the reason."),
            ("a.cs", "// See the reason."),
        ):
            with self.subTest(file=name):
                marked = self.bait(name, f"\ufeff{written}\nx\n")
                found = prose_lint.check_file(marked, {"comment-added"})
                self.assertEqual([(1, "comment-added")], [(line, rule) for line, rule, _ in found])

    def test_a_missing_package_names_the_remedy_rather_than_a_traceback(self) -> None:
        """A stale hook imports the gate in-process, where its script block installs nothing.

        The child runs it the way that snippet did, its handler swallowing the exit's message.
        """
        stale = (
            "import runpy, shutil, sys, tempfile\n"
            "with tempfile.TemporaryDirectory() as tmp:\n"
            "    script = shutil.copy(sys.argv[1], tmp)\n"
            "    if sys.argv[2] == 'packages':\n"
            "        sys.modules['markdown_it'] = None\n"
            "        shutil.copy(sys.argv[1].replace('prose_lint.py', 'prose-gate.json'), tmp)\n"
            "        shutil.copy(sys.argv[1].replace('prose_lint.py', 'markdown_toc.py'), tmp)\n"
            "    try:\n"
            "        runpy.run_path(script, run_name='__main__')\n"
            "    except SystemExit as exc:\n"
            "        sys.exit(exc.code if isinstance(exc.code, int) else 1)\n"
        )
        for missing in ("packages", "data"):
            with self.subTest(missing=missing):
                done = subprocess.run(
                    [sys.executable, "-c", stale, str(PROSE_LINT_SCRIPT), missing],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                    check=False,
                )
                self.assertEqual(1, done.returncode)
                self.assertNotIn("Traceback", done.stderr)
                self.assertIn("uv run --no-project --script", done.stderr)
                self.assertIn("hub_fetch_run.py", done.stderr)

    def test_the_local_shim_offers_the_gate_s_own_command_line(self) -> None:
        """The shim builds its parser from the same data, and answers `--help` without uv."""
        shim = REPO / "scripts" / "prose_lint.py"
        env = dict(os.environ) | {"COLUMNS": "100", "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"}
        shown = subprocess.run(
            [sys.executable, str(shim), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=True,
        ).stdout
        with mock.patch.dict(os.environ, {"COLUMNS": "100", "NO_COLOR": "1"}):
            expected = prose_lint.argument_parser(prose_lint.BASE).format_help()
        self.assertEqual(expected, shown)

    def test_a_file_with_no_lexer_is_named_as_plain_text(self) -> None:
        """No comment rule could read it, so a comment rule's clean run over it is no clean pass."""
        plain = self.bait("notes.unknownsuffix", "# Two things. Here.\n")
        known = self.bait("tool.sh", "# One thing.\n")
        err = self.scope_line([plain, known], ["--check", "comment-wrap"])
        self.assertIn(f"1 file(s) with no lexer read as plain text: {plain.as_posix()!r}", err)
        self.assertNotIn("tool.sh", err)

    def test_a_format_holding_no_comments_is_not_named(self) -> None:
        lock = self.bait("data.lock", "x\n")
        self.assertNotIn("plain text", self.scope_line([lock], []))

    def test_a_long_plain_list_is_cut_to_five_names(self) -> None:
        baits = [self.bait(f"notes{n}.unknownsuffix", "x\n") for n in range(6)]
        err = self.scope_line(baits, ["--check", "comment-wrap"])
        self.assertIn("6 file(s) with no lexer read as plain text", err)
        self.assertIn(f"{baits[4].as_posix()!r} and more", err)
        self.assertNotIn(baits[5].as_posix(), err)

    def test_the_diff_scoped_line_names_a_plain_file_too(self) -> None:
        """The environment override is cleared, since it stands `comment-added` down."""
        bait = self.bait("notes.unknownsuffix", "# Two things. Here.\n")
        with (
            mock.patch.dict(os.environ, {"PROSE_ALLOW_COMMENTS": ""}),
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(
                prose_lint, "changed_lines", return_value={"notes.unknownsuffix": {1}}
            ),
        ):
            err = self.scope_line([bait], ["--check", "comment-added", "--diff", "HEAD"])
        self.assertIn("1 changed line(s)", err)
        self.assertIn("read as plain text: 'notes.unknownsuffix'", err)

    def test_a_byte_order_mark_leaves_a_first_line_fence_opening(self) -> None:
        """Read as text before the fence, the mark inverted which lines the fence held."""
        marked = self.bait("a.md", "\ufeff```sh\nx; y\n```\n\nOne; two.\n")
        found = prose_lint.check_file(marked, {"semicolon"})
        self.assertEqual([5], [line for line, _rule, _message in found])

    def test_the_character_set_rule_still_reads_a_byte_order_mark(self) -> None:
        """The structural readers drop the mark, and the character-set rule still reports it."""
        for name, text in (("a.ps1", "# See the reason.\n"), ("a.md", "```sh\nx\n```\n")):
            with self.subTest(file=name):
                marked = self.bait(name, f"\ufeff{text}")
                found = prose_lint.check_file(marked, {"charset-unknown"})
                self.assertEqual([1], [line for line, _, message in found if "U+FEFF" in message])

    def test_a_path_under_no_repository_is_refused_rather_than_scoped_to_nothing(self) -> None:
        """A diff needs a repository, and having none is an error rather than an empty scope.

        Discovery falls back to a filesystem walk, and an empty scope would drop every file it found
        and report a clean run. The refusal now comes from the diff itself, which is where the
        impossibility actually is. A guard comparing the scan root against the process's own root
        could not see this at all. That is because there is no root to differ from.
        """
        # A real directory, since a path that does not exist is refused earlier for another reason.
        # That would pass this assertion without ever reaching the diff.
        loose = self.tmp / "loose"
        loose.mkdir()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(2, prose_lint.main(["--diff", "HEAD", str(loose)]))
        self.assertIn("cannot diff against", err.getvalue())

    def test_list_files_still_reports_scope_across_repositories(self) -> None:
        """It reports the scan scope and never consults the diff, so no diff failure reaches it."""
        clean = self.tmp / "clean.md"
        clean.write_text("fine\n", encoding="utf-8")
        other = self.tmp / "other"
        other.mkdir()
        with (
            mock.patch.object(
                prose_lint, "repo_root", side_effect=lambda p: "/hub" if str(p) == "." else "/other"
            ),
            mock.patch.object(prose_lint, "discover", return_value=[clean]),
        ):
            self.assertEqual(0, prose_lint.main(["--list-files", "--diff", "HEAD", str(other)]))

    def test_a_matching_repository_is_not_refused(self) -> None:
        """The ordinary case, kept as the floor under every narrowing rule above it."""
        clean = self.tmp / "clean.md"
        clean.write_text("Nothing here breaks a rule.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value="/hub"),
            mock.patch.object(prose_lint, "discover", return_value=[clean]),
            mock.patch.object(prose_lint, "changed_lines", return_value={}),
        ):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_diff_scope_keeps_a_wrapped_sentence_edited_on_a_continuation_line(self) -> None:
        words = ["word"] * (prose_lint.SENTENCE_WORD_CAP + 6)
        bait = self.tmp / "wrapped.md"
        text = " ".join(words[:10]) + "\n" + " ".join(words[10:20]) + "\n" + " ".join(words[20:])
        bait.write_text(text + ".\n", encoding="utf-8")
        argv = ["--check", "sentence-length", "--diff", "HEAD"]
        for changed, code in (({2}, 1), ({9}, 0)):
            with self.subTest(changed=changed):
                out = io.StringIO()
                with (
                    mock.patch.object(prose_lint, "discover", return_value=[bait]),
                    mock.patch.object(
                        prose_lint, "changed_lines", return_value={prose_lint.rel(bait): changed}
                    ),
                    contextlib.redirect_stdout(out),
                ):
                    self.assertEqual(code, prose_lint.main(argv))
                if code:
                    self.assertIn(":2: sentence-length", out.getvalue())

    def test_diff_scope_reports_only_the_changed_lines(self) -> None:
        """A finding on an untouched line is the backlog, which the diff run must not attribute."""
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\nA clean line.\n{DUP} again\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
            mock.patch.object(
                prose_lint, "changed_lines", return_value={prose_lint.rel(bait): {3}}
            ),
        ):
            self.assertEqual(1, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))
        with (
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
            mock.patch.object(
                prose_lint, "changed_lines", return_value={prose_lint.rel(bait): {2}}
            ),
        ):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_a_file_outside_the_diff_is_dropped_entirely(self) -> None:
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"other.md": {1}}),
        ):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_a_failed_diff_is_an_error_rather_than_a_wider_or_narrower_scan(self) -> None:
        """An unusable diff has three answers, and only one of them is honest.

        Scoping to nothing reports a clean run, which is a false pass. Widening to the whole tree
        reports the existing backlog as though this change introduced it. That is what a CI adoption
        hits first: an unresolvable base turned PhotoCleaner's first run into 420 findings its
        branch never touched. Failing names the cause and asserts neither.

        The exit code is distinct from a findings exit, so a caller can tell "the gate could not
        run" from "the gate ran and found something".
        """
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
            mock.patch.object(prose_lint, "changed_lines", return_value=None),
        ):
            self.assertEqual(2, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_an_empty_diff_value_takes_the_refusal_rather_than_widening(self) -> None:
        """An empty value is a base that failed to compute, never a request for a whole tree.

        A caller substituting a command's output, `--diff "$(git merge-base origin/develop HEAD)"`,
        passes an empty string whenever that command fails. Read as truthiness the option vanishes,
        and the refusal `main` holds for a base it cannot resolve is never reached. The run then
        reports the whole tree's backlog as though the change introduced it.
        """
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
            mock.patch.object(prose_lint, "changed_lines", return_value=None) as changed,
        ):
            self.assertEqual(2, prose_lint.main(["--check", "dupword", "--diff", ""]))
        # Pins that the resolver received the empty value itself, rather than a coerced stand-in.
        self.assertEqual("", changed.call_args.args[0])

    def test_list_files_prints_the_scope_and_reports_nothing(self) -> None:
        """The audit path for the sweep scope exits 0 even on a tree full of findings."""
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\n", encoding="utf-8")
        with mock.patch.object(prose_lint, "discover", return_value=[bait]):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--list-files"]))

    def test_summary_mode_reports_the_totals_without_the_per_finding_lines(self) -> None:
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\n", encoding="utf-8")
        with mock.patch.object(prose_lint, "discover", return_value=[bait]):
            self.assertEqual(1, prose_lint.main(["--check", "dupword", "--summary"]))

    def test_an_unreadable_file_is_skipped_rather_than_raising(self) -> None:
        """A sweep is scoped by what git tracks, which includes files this process cannot decode."""
        blob = self.tmp / "payload.md"
        blob.write_bytes(b"\xff\xfe not utf-8\n")
        self.assertEqual([], prose_lint.check_file(blob, {"dupword"}))
        self.assertEqual([], prose_lint.check_file(self.tmp / "absent.md", {"dupword"}))


class TestScanRootDecidesTheRuleSet(unittest.TestCase):
    """The rule set follows the repository being scanned, never the directory the caller stands in.

    Read from `.`, the exemption discarded home-path on a release repository whenever the caller
    happened to stand in an operational one. In that case it announced the skip on stderr and exited
    0. That silences the rule that exists because real paths reached a public comment.

    Every case here gives the two roots *different* models. `TestOperationalExemption` above mocks
    `repo_root` to one value for every argument. That cannot tell the caller's repository from the
    scanned one, and is why this defect survived it.
    """

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.operational = self._repo("operational", ("repo-config", "operational", "develop.json"))
        self.release = self._repo("release", ("repo-config", "develop.json"))
        self.bait = self.release / "runbook.md"
        self.bait.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")

    def _repo(self, name: str, payload: tuple[str, ...]) -> Path:
        root = self.tmp / name
        target = root.joinpath(*payload)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}\n", encoding="utf-8")
        return root

    def _roots(self, cwd: Path, scanned: Path) -> Callable[[object], str]:
        """Resolve `.` to one repository and every other path to another."""
        return lambda p: str(cwd) if str(p) == "." else str(scanned)

    def test_standing_in_an_operational_repo_does_not_exempt_a_release_repo(self) -> None:
        """The defect: the caller's directory turned the rule off on the repository being scanned."""
        with (
            mock.patch.object(
                prose_lint, "repo_root", side_effect=self._roots(self.operational, self.release)
            ),
            mock.patch.object(prose_lint, "discover", return_value=[self.bait]),
        ):
            self.assertEqual(1, prose_lint.main([str(self.release), "--check", "home-path"]))
        self.assertNotIn("operational repository", self.err.getvalue())

    def test_standing_in_a_release_repo_does_not_un_exempt_an_operational_repo(self) -> None:
        """A non-runbook file remains checked in every repository."""
        runbook = self.operational / "runbook.md"
        runbook.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")
        with (
            mock.patch.object(
                prose_lint, "repo_root", side_effect=self._roots(self.release, self.operational)
            ),
            mock.patch.object(prose_lint, "discover", return_value=[runbook]),
        ):
            self.assertEqual(1, prose_lint.main([str(self.operational), "--check", "home-path"]))
        self.assertNotIn("operational repository", self.err.getvalue())

    def test_paths_spanning_two_repositories_refuse_rather_than_pick_one(self) -> None:
        """Two repositories declare two models, and one rule set cannot be correct for both."""
        with mock.patch.object(prose_lint, "repo_root", side_effect=lambda p: str(Path(p))):
            self.assertEqual(
                2,
                prose_lint.main([str(self.release), str(self.operational), "--check", "home-path"]),
            )
        self.assertIn("more than one repository", self.err.getvalue())

    def test_a_path_that_does_not_exist_is_refused_rather_than_absorbed(self) -> None:
        """`discover` reads a non-file, non-directory argument as `.`.

        A typo therefore scanned the caller's directory while the rule set anchored on the missing
        path's parent. So the run described one tree and judged it by another.
        """
        with mock.patch.object(prose_lint, "repo_root", return_value=""):
            self.assertEqual(
                2, prose_lint.main([str(self.tmp / "no-such-dir"), "--check", "home-path"])
            )
        self.assertIn("not a file or a directory", self.err.getvalue())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "mkfifo is POSIX only")
    def test_a_path_that_exists_but_is_neither_a_file_nor_a_directory_is_refused(self) -> None:
        """A FIFO, a socket, and a device all exist, and `discover` reads each of them as `.`.

        Testing for existence therefore left the hole open on everything that is not a typo.
        """
        fifo = self.tmp / "a-fifo"
        os.mkfifo(fifo)
        self.assertTrue(fifo.exists())
        with mock.patch.object(prose_lint, "repo_root", return_value=""):
            self.assertEqual(2, prose_lint.main([str(fifo), "--check", "home-path"]))
        self.assertIn("not a file or a directory", self.err.getvalue())

    def test_a_path_holding_a_space_or_comma_is_quoted_in_the_refusal(self) -> None:
        """Joined bare, one path with a comma in it reads as two paths and the message misleads."""
        awkward = self.tmp / "a dir, with comma"
        with mock.patch.object(prose_lint, "repo_root", return_value=""):
            self.assertEqual(2, prose_lint.main([str(awkward), "--check", "home-path"]))
        self.assertIn(repr(str(awkward)), self.err.getvalue())

    def test_repository_roots_are_quoted_in_the_span_refusal(self) -> None:
        spaced = self.tmp / "root with space"
        spaced.mkdir()
        with mock.patch.object(prose_lint, "repo_root", side_effect=lambda p: str(Path(p))):
            self.assertEqual(
                2, prose_lint.main([str(self.release), str(spaced), "--check", "home-path"])
            )
        self.assertIn(repr(str(spaced)), self.err.getvalue())

    def test_an_existing_path_is_not_refused_by_that_check(self) -> None:
        """The guard must not reject the ordinary case it sits in front of."""
        good = self.tmp / "good.md"
        good.write_text("Nothing here breaks a rule.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=""),
            mock.patch.object(prose_lint, "discover", return_value=[good]),
        ):
            self.assertEqual(0, prose_lint.main([str(good), "--check", "home-path"]))
        self.assertNotIn("do not exist", self.err.getvalue())

    def test_several_paths_under_no_repository_are_not_a_conflict(self) -> None:
        """Only a repository declares a model, so two loose paths are not ambiguous.

        Refusing on distinct filesystem paths broke the ordinary multi-file invocation outside a
        checkout, where every argument resolves somewhere different.
        """
        loose = self.tmp / "loose"
        (loose / "docs").mkdir(parents=True)
        one, two = loose / "a.md", loose / "docs" / "b.md"
        for target in (one, two):
            target.write_text("Nothing to find here.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=""),
            mock.patch.object(prose_lint, "discover", return_value=[one, two]),
        ):
            self.assertEqual(0, prose_lint.main([str(one), str(two), "--check", "home-path"]))
        self.assertNotIn("more than one repository", self.err.getvalue())

    def test_one_repository_plus_a_loose_path_is_not_a_conflict(self) -> None:
        """One model is in play, so there is nothing to disambiguate."""
        loose = self.tmp / "loose"
        loose.mkdir()
        bait = loose / "notes.md"
        bait.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")
        with (
            mock.patch.object(
                prose_lint,
                "repo_root",
                side_effect=lambda p: str(self.release) if Path(p) == self.release else "",
            ),
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
        ):
            # The one repository in play is a release repo, so home-path stays on and finds it.
            self.assertEqual(
                1, prose_lint.main([str(self.release), str(loose), "--check", "home-path"])
            )
        self.assertNotIn("more than one repository", self.err.getvalue())

    def test_a_loose_file_anchors_on_its_own_parent_rather_than_on_the_caller(self) -> None:
        """The fallback must not reintroduce the dependency the fix removes.

        A *file* argument is the case that matters. Anchoring it on `.` puts the caller's directory
        back in charge, so scanning a loose file from inside an operational repository exempts it.
        Passing a directory here would not exercise that branch at all, which is how the earlier
        version of this test let the regression through.
        """
        loose = self.tmp / "loose"
        loose.mkdir()
        bait = loose / "notes.md"
        bait.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")
        # The caller stands somewhere operational; the scanned file's own directory does not.
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=""),
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
        ):
            self.assertEqual(1, prose_lint.main([str(bait), "--check", "home-path"]))
        self.assertNotIn("operational repository", self.err.getvalue())

    def test_a_loose_directory_anchors_on_itself(self) -> None:
        loose = self.tmp / "loose"
        loose.mkdir()
        bait = loose / "notes.md"
        bait.write_text(f"Deploy into {NIX_HOME}/stack here.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=""),
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
        ):
            self.assertEqual(1, prose_lint.main([str(loose), "--check", "home-path"]))
        self.assertNotIn("operational repository", self.err.getvalue())


class TestDiffScopeFloor(unittest.TestCase):
    """The assertion every `--diff` verdict rests on, that the run matched something it was given.

    Four routes to the same false clean are on record, each closed by a guard written after a
    reviewer noticed it:

    - an unresolvable base widening to a whole-tree scan
    - a multi-line `paths` input read only to its first newline
    - a diff taken in one repository while scanning another
    - a path under no repository at all

    Per-route guards are the wrong shape for a fifth, because the fifth is found by a reviewer or
    not at all. This asserts the floor instead.

    Zero is not the test on its own. A change touching only files the rules do not read matches
    nothing and is honestly clean. So the comparison is against the diff's own list of files this
    run could have read.
    """

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def test_a_diff_naming_readable_files_that_match_nothing_is_refused(self) -> None:
        """The floor itself: a non-empty diff, a readable file in it, and nothing scanned."""
        named = self.tmp / "named.md"
        named.write_text("A clean line.\n", encoding="utf-8")
        elsewhere = self.tmp / "elsewhere.md"
        elsewhere.write_text("A clean line.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[elsewhere]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"named.md": {1}}),
        ):
            self.assertEqual(2, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))
        self.assertIn("named.md", self.err.getvalue())

    def test_a_diff_of_only_unreadable_files_is_a_clean_run(self) -> None:
        """The honest limit, and the reason zero alone cannot be the test.

        An image or a lock file is a real change the rules do not read. So it matches nothing and
        the run is clean rather than broken. Refusing here would make the gate cry wolf on a commit
        that adds a logo, which is how a safety check stops being read.
        """
        blob = self.tmp / "logo.png"
        blob.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00binary")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"logo.png": {1}}),
        ):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_a_diff_naming_a_file_that_no_longer_exists_is_a_clean_run(self) -> None:
        """A deletion names a path with nothing behind it, which this run cannot have read."""
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"gone.md": {1}}),
        ):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_an_empty_diff_is_not_a_scoping_failure(self) -> None:
        """A branch level with its base names no files, which is a result rather than a fault."""
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[]),
            mock.patch.object(prose_lint, "changed_lines", return_value={}),
        ):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_a_run_that_matched_a_file_asserts_nothing_further(self) -> None:
        """The floor is a floor. One match clears it, and the findings decide the exit code."""
        bait = self.tmp / "bait.md"
        bait.write_text(f"{DUP} thing\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[bait]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"bait.md": {1}}),
        ):
            self.assertEqual(1, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_a_deliberately_narrowed_scan_is_not_told_the_narrowing_is_a_defect(self) -> None:
        """Asking about one subtree while the change sits in another is a request, not a failure."""
        (self.tmp / "scripts").mkdir()
        changed = self.tmp / "scripts" / "tool.py"
        changed.write_text("# A clean comment.\n", encoding="utf-8")
        narrowed = self.tmp / "catalog"
        narrowed.mkdir()
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"scripts/tool.py": {1}}),
        ):
            self.assertEqual(
                0, prose_lint.main(["--check", "dupword", "--diff", "HEAD", str(narrowed)])
            )

    def test_an_excluded_file_is_not_counted_as_one_the_run_should_have_read(self) -> None:
        """`--exclude` removes a file from the scan, so it cannot also be evidence of a failure."""
        skipped = self.tmp / "vendor.md"
        skipped.write_text("A clean line.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"vendor.md": {1}}),
        ):
            self.assertEqual(
                0, prose_lint.main(["--check", "dupword", "--diff", "HEAD", "--exclude", "vendor"])
            )

    def test_a_generated_tree_is_not_counted_as_one_the_run_should_have_read(self) -> None:
        """Discovery drops `reports/`, so a change confined to it matches nothing by design."""
        (self.tmp / "reports").mkdir()
        generated = self.tmp / "reports" / "divergences.md"
        generated.write_text("A clean line.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[]),
            mock.patch.object(
                prose_lint, "changed_lines", return_value={"reports/divergences.md": {1}}
            ),
        ):
            self.assertEqual(0, prose_lint.main(["--check", "dupword", "--diff", "HEAD"]))

    def test_diff_keys_resolve_against_the_repository_rather_than_the_working_directory(
        self,
    ) -> None:
        """The fifth route, which no per-route guard covers and this one found.

        Run from a subdirectory, `git diff` reports repository-relative keys while discovery keys
        off the directory the run started in. So the intersection is empty and the run reports
        clean. Reading the diff's paths against the working directory would leave this list empty in
        exactly that case. That would make the floor silent where it is most needed.
        """
        (self.tmp / "scripts").mkdir()
        nested = self.tmp / "scripts" / "tool.py"
        nested.write_text("# A clean comment.\n", encoding="utf-8")
        found = prose_lint.unread_diff_files({"scripts/tool.py": {1}}, ["."], (), self.tmp)
        self.assertEqual(["scripts/tool.py"], found)

    def test_an_absolute_path_argument_still_resolves_against_the_repository(self) -> None:
        """An absolute argument covering the changed file must not empty the unread list.

        Keying the diff's paths with the working-directory-relative form instead of the
        repository-relative one leaves an absolute argument matching nothing, so the run exits 0.
        """
        (self.tmp / "scripts").mkdir()
        changed = self.tmp / "scripts" / "tool.py"
        changed.write_text("# A clean comment.\n", encoding="utf-8")
        with (
            mock.patch.object(prose_lint, "repo_root", return_value=str(self.tmp)),
            mock.patch.object(prose_lint, "discover", return_value=[]),
            mock.patch.object(prose_lint, "changed_lines", return_value={"scripts/tool.py": {1}}),
        ):
            self.assertEqual(
                2,
                prose_lint.main(
                    ["--check", "dupword", "--diff", "HEAD", str(self.tmp / "scripts")]
                ),
            )

    def test_asked_about_reads_a_prefix_as_a_directory_boundary(self) -> None:
        """`catalog` must not claim `catalogue/x.md`, which shares its first seven characters."""
        self.assertTrue(prose_lint.asked_about("catalog/x.md", ["catalog"]))
        self.assertTrue(prose_lint.asked_about("catalog/x.md", ["catalog/"]))
        self.assertTrue(prose_lint.asked_about("README.md", ["README.md"]))
        self.assertTrue(prose_lint.asked_about("anything/at/all.md", ["."]))
        self.assertFalse(prose_lint.asked_about("catalogue/x.md", ["catalog"]))
        self.assertFalse(prose_lint.asked_about("docs/x.md", ["catalog"]))


class ExclusionsRepository(unittest.TestCase):
    """A repository declaring one vendored path in `.github/prose-gate-excludes`, for the cases below.

    It holds no case of its own, so the runner collects nothing from it.
    """

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".github").mkdir()
        (self.root / ".github" / "prose-gate-excludes").write_bytes(
            b"  # Pinned upstream file.  \r\n  vendor/upstream.md  \r\n"
        )
        vendor = self.root / "vendor" / "upstream.md"
        vendor.parent.mkdir()
        vendor.write_text("Clean vendored prose.\n", encoding="utf-8")
        (self.root / "authored.md").write_text("Clean authored prose.\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *args: str) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.email=gate@example.invalid",
                "-c",
                "user.name=gate test",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            capture_output=True,
        )


class TestReusableGateExclusions(ExclusionsRepository):
    """The composite action keeps vendored content out without narrowing the authored scan."""

    def run_action(self) -> subprocess.CompletedProcess[str]:
        return run_prose_gate_action(self.root)

    def test_a_declared_vendored_path_does_not_block_the_gate(self) -> None:
        (self.root / "vendor" / "upstream.md").write_text(
            f"Vendored {DUP} words.\n", encoding="utf-8"
        )
        result = self.run_action()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Excluding 1 path(s)", result.stderr)

    def test_an_exclusion_shaped_like_a_command_is_echoed_inert(self) -> None:
        (self.root / ".github" / "prose-gate-excludes").write_bytes(
            b"vendor/x##[error]forged\nvendor/a\r::error::forged\n"
        )
        result = self.run_action()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual([], forged_lines(result.stdout + result.stderr))
        self.assertIn("vendor/x##\\x5berror]forged", result.stderr)
        self.assertIn("vendor/a\\x0d::error::forged", result.stderr)

    def test_an_empty_contract_is_no_exclusions(self) -> None:
        (self.root / ".github" / "prose-gate-excludes").write_bytes(b"")
        result = self.run_action()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Excluding 0 path(s)", result.stderr)

    def test_an_ordinary_authored_file_remains_in_scope(self) -> None:
        (self.root / "vendor" / "upstream.md").write_text(
            f"Vendored {DUP} words.\n", encoding="utf-8"
        )
        (self.root / "authored.md").write_text(f"Authored {DUP} words.\n", encoding="utf-8")
        result = self.run_action()
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("authored.md:1: dupword", result.stdout)
        self.assertNotIn("vendor/upstream.md:1", result.stdout)


class TestTheGateReadsTheExclusionsItself(ExclusionsRepository):
    """A hook calls the gate with no `--exclude`, so the gate itself must honor the declared file.

    Read only by the composite action, a commit touching an excluded path would fail locally on a
    finding CI deliberately suppresses.
    """

    def run_gate(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(PROSE_LINT_SCRIPT), *args],
            cwd=cwd or self.root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
        )

    def test_a_hook_naming_an_excluded_staged_path_passes(self) -> None:
        (self.root / "vendor" / "upstream.md").write_text(
            f"Vendored {DUP} words.\n", encoding="utf-8"
        )
        self.git("add", "vendor/upstream.md")
        result = self.run_gate("--skip-generated", "--diff-commit", "--", "vendor/upstream.md")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Excluding 1 path(s) from .github/prose-gate-excludes", result.stderr)

    def test_the_file_is_read_from_the_repository_not_the_working_directory(self) -> None:
        (self.root / "vendor" / "upstream.md").write_text(
            f"Vendored {DUP} words.\n", encoding="utf-8"
        )
        result = self.run_gate("--diff", "HEAD", "--", ".", cwd=self.root / "vendor")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Excluding 1 path(s)", result.stderr)

    def test_an_authored_file_beside_an_excluded_one_is_still_read(self) -> None:
        (self.root / "vendor" / "upstream.md").write_text(
            f"Vendored {DUP} words.\n", encoding="utf-8"
        )
        (self.root / "authored.md").write_text(f"Authored {DUP} words.\n", encoding="utf-8")
        result = self.run_gate("--diff", "HEAD", "--", "vendor/upstream.md", "authored.md")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("authored.md:1: dupword", result.stdout)
        self.assertNotIn("vendor/upstream.md:1", result.stdout)

    def test_no_file_means_no_exclusions_and_no_note(self) -> None:
        (self.root / ".github" / "prose-gate-excludes").unlink()
        (self.root / "vendor" / "upstream.md").write_text(
            f"Vendored {DUP} words.\n", encoding="utf-8"
        )
        result = self.run_gate("--diff", "HEAD", "--", ".")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("vendor/upstream.md:1: dupword", result.stdout)
        self.assertNotIn("Excluding", result.stderr)


class TestTheScanScopeIsTheScopeReported(unittest.TestCase):
    """What the run read, against real repositories rather than a mocked answer about them.

    Every false clean on record lives in the join between two coordinate systems:

    - A diff names files relative to the repository top level.
    - A path argument arrives in whatever form the caller typed.

    Mocking `repo_root` or `discover` supplies that join already made, so the cases below build
    repositories and let git answer. Both defects were reported clean by the 210-case suite at
    `e2a99f1`, which was green in full, and both are here.

    The invariant is this. The rule set, the file set, the diff, and the keys that join the last two
    are all read from the repository being scanned. None of them is read from the directory the
    process happens to stand in. A verdict states the scope it covered, since reading nothing prints
    what finding nothing prints otherwise.
    """

    BAIT = "# New\n\nA line with a repeated the the word in it.\n"

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def git(self, root: Path, *args: str) -> None:
        # Signing is disabled explicitly, since a host that signs by default cannot commit here.
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.email=gate@example.invalid",
                "-c",
                "user.name=gate test",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    def repo(self, name: str = "repo") -> Path:
        """A real repository holding one committed clean file, which is the base every case diffs."""
        root = self.tmp / name
        root.mkdir()
        self.git(root, "init", "-q")
        (root / "DOC.md").write_text("# Doc\n\nA clean line.\n", encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "base")
        return root

    def run_in(self, cwd: Path, *argv: str) -> int:
        with contextlib.chdir(cwd):
            return prose_lint.main(["--check", "dupword", *argv])

    def test_an_absolute_path_argument_reads_what_the_relative_one_reads(self) -> None:
        """The reported defect: same directory, same repository, same ref, and a clean verdict.

        `prose_lint.py . --diff BASE` reported the finding while
        `prose_lint.py /abs/path --diff BASE` reported nothing and exited 0. Discovery returned
        absolute paths and the diff named repository-relative ones. So the intersection was empty,
        and an empty intersection is what a clean tree looks like. The same-root guard could not
        fire, because the run genuinely was in the right repository.
        """
        root = self.repo()
        (root / "DOC.md").write_text(self.BAIT, encoding="utf-8")
        self.git(root, "commit", "-qam", "change")
        self.assertEqual(1, self.run_in(root, ".", "--diff", "HEAD~1"))
        self.assertEqual(1, self.run_in(root, str(root), "--diff", "HEAD~1"))

    def test_an_untracked_file_is_in_the_scope_of_the_change_that_adds_it(self) -> None:
        """The second reported defect, on identical bytes either side of a `git add`.

        A new file read clean while unstaged and reported its findings the moment it was committed.
        `git diff` never names an untracked file, so a change whose whole point is adding one is
        scoped to nothing. A change is exactly when a new file is most worth reading.
        """
        root = self.repo()
        (root / "NEW.md").write_text(self.BAIT, encoding="utf-8")
        self.assertEqual(1, self.run_in(root, ".", "--diff", "HEAD"))
        self.git(root, "add", "NEW.md")
        self.assertEqual(1, self.run_in(root, ".", "--diff", "HEAD"))

    def test_an_untracked_file_is_read_by_a_whole_tree_sweep_too(self) -> None:
        """`git ls-files` omits it as well, so the hole was never particular to `--diff`.

        A sweep was the documented way to check what a diff-scoped run might have missed. It passed
        over the same file for its own reason.
        """
        root = self.repo()
        (root / "NEW.md").write_text(self.BAIT, encoding="utf-8")
        self.assertEqual(1, self.run_in(root, "."))

    def test_an_ignored_file_is_read_by_neither(self) -> None:
        """A build output is not authored text, so the widening stops where git's own rule does."""
        root = self.repo()
        (root / ".gitignore").write_text("generated/\n", encoding="utf-8")
        self.git(root, "add", ".gitignore")
        self.git(root, "commit", "-qm", "ignore")
        (root / "generated").mkdir()
        (root / "generated" / "out.md").write_text(self.BAIT, encoding="utf-8")
        self.assertEqual(0, self.run_in(root, "."))
        self.assertEqual(0, self.run_in(root, ".", "--diff", "HEAD"))

    def test_a_generated_tree_stays_out_when_the_file_in_it_is_untracked(self) -> None:
        """The generated-tree rule is about who wrote the prose, so tracking does not change it."""
        root = self.repo()
        (root / "reports").mkdir()
        (root / "reports" / "audit.md").write_text(self.BAIT, encoding="utf-8")
        self.assertEqual(0, self.run_in(root, "."))

    def test_a_hook_naming_a_staged_file_in_a_generated_tree_passes(self) -> None:
        """A commit staging a report names it, and the hook must not read what a sweep skips.

        Read as named, the file reports its bait. The same file under `--skip-generated` is dropped,
        so a hook keeps no copy of `generated_trees` to stay out of that tree.
        """
        root = self.repo()
        (root / "reports" / "run").mkdir(parents=True)
        (root / "reports" / "run" / "audit.md").write_text(self.BAIT, encoding="utf-8")
        self.git(root, "add", "-A")
        named = ("--diff", "HEAD", "--", "reports/run/audit.md")
        self.assertEqual(1, self.run_in(root, *named))
        self.assertEqual(0, self.run_in(root, "--skip-generated", *named))

    def test_skip_generated_reads_the_trees_the_repository_declares(self) -> None:
        """The repository's own `generated_trees` entry is honored, and an authored file is read."""
        root = self.repo()
        (root / ".prose-gate.json").write_text('{"generated_trees": ["out"]}\n', encoding="utf-8")
        (root / "out").mkdir()
        (root / "out" / "page.md").write_text(self.BAIT, encoding="utf-8")
        (root / "NEW.md").write_text(self.BAIT, encoding="utf-8")
        self.git(root, "add", "-A")
        argv = ("--skip-generated", "--diff", "HEAD", "--")
        self.assertEqual(0, self.run_in(root, *argv, "out/page.md"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(1, self.run_in(root, *argv, "out/page.md", "NEW.md"))
        self.assertIn("NEW.md:3: dupword", out.getvalue())
        self.assertNotIn("out/page.md", out.getvalue())

    def test_a_hook_naming_its_staged_paths_leaves_an_untracked_file_unread(self) -> None:
        """An untracked scratch file refused every commit while the hook scanned the whole tree."""
        root = self.repo()
        (root / "note.md").write_text(self.BAIT, encoding="utf-8")
        (root / "DOC.md").write_text("# Doc\n\nA clean line, edited.\n", encoding="utf-8")
        self.git(root, "add", "DOC.md")
        self.assertEqual(1, self.run_in(root, ".", "--diff", "HEAD"))
        self.assertEqual(0, self.run_in(root, "--skip-generated", "--diff", "HEAD", "--", "DOC.md"))

    def test_a_hook_in_a_linked_worktree_names_paths_from_several_directories(self) -> None:
        """Git hands such a hook `GIT_DIR`, and under it each named directory read as its own top.

        So two staged files in two directories were refused as spanning two repositories.
        """
        root = self.repo()
        (root / "a").mkdir()
        (root / "b").mkdir()
        (root / "a" / "one.md").write_text(self.BAIT, encoding="utf-8")
        (root / "b" / "two.md").write_text("# Two\n\nA clean line.\n", encoding="utf-8")
        self.git(root, "add", "-A")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(root / ".git")}):
            found = prose_lint.repo_root(root / "a" / "one.md")
            self.assertEqual(root.resolve(), Path(found).resolve())
            code = self.run_in(root, "--diff", "HEAD", "--", "a/one.md", "b/two.md")
        self.assertEqual(1, code)
        self.assertNotIn("more than one repository", self.err.getvalue())

    def test_a_hook_in_a_linked_worktree_names_a_subdirectory(self) -> None:
        """Under `GIT_DIR` the named directory was read as the top, so the top's ignores lapsed."""
        root = self.repo()
        (root / "sub").mkdir()
        (root / ".gitignore").write_text("sub/scratch.md\n", encoding="utf-8")
        (root / "sub" / "a.md").write_text("# A\n\nA clean line.\n", encoding="utf-8")
        (root / "sub" / "scratch.md").write_text(self.BAIT, encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "sub")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(root / ".git")}):
            self.assertEqual([root / "sub" / "a.md"], prose_lint.tracked_paths(root / "sub"))
            self.assertEqual([], prose_lint.untracked_paths(root / "sub"))
            self.assertEqual(0, self.run_in(root, "sub"))

    def test_each_scanned_tree_read_answers_for_the_directory_it_names(self) -> None:
        """An inherited `GIT_DIR` naming another repository, shallow, answers none of these reads."""
        source = self.repo("source")
        (source / "ONLY.md").write_text("# Only\n\nA clean line.\n", encoding="utf-8")
        self.git(source, "add", "-A")
        self.git(source, "commit", "-qm", "only")
        self.git(self.tmp, "clone", "-q", "--depth", "1", source.as_uri(), "shallow")
        root = self.repo()
        (root / "ROOT.md").write_text("# Root\n\nA clean line.\n", encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "root")
        (root / "DOC.md").write_text(self.BAIT, encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.tmp / "shallow" / ".git")}):
            self.assertEqual([root / "DOC.md", root / "ROOT.md"], prose_lint.tracked_paths(root))
            self.assertEqual([], prose_lint.untracked_paths(root))
            self.assertFalse(prose_lint.shallow_checkout(root))
            self.assertFalse(prose_lint.once_tracked(str(root), "ONLY.md"))
            self.assertEqual("DOC.md\n", prose_lint.git_bytes(root, "diff --name-only", "HEAD"))

    @unittest.skipUnless(os.name == "posix", "the hook below is written for a POSIX shell")
    def test_a_commit_naming_paths_keeps_the_index_it_hands_its_hook(self) -> None:
        """`git commit <paths>` hands the hook the index that commit records, not the checkout's.

        Here the checkout's index has dropped `sub/kept.md`, which an ignore then hides. The
        commit still records it, so a hook scanning `sub` reads it. Dropping `GIT_INDEX_FILE`
        with `GIT_DIR` would lose it, and inheriting `GIT_DIR` would read the ignored file too.
        """
        root = self.repo()
        (root / "sub").mkdir()
        (root / ".gitignore").write_text("sub/kept.md\nsub/scratch.md\n", encoding="utf-8")
        (root / "sub" / "a.md").write_text("# A\n\nA clean line.\n", encoding="utf-8")
        (root / "sub" / "kept.md").write_text(self.BAIT, encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "add", "-f", "sub/kept.md")
        self.git(root, "commit", "-qm", "sub")
        tree = self.tmp / "linked"
        self.git(root, "worktree", "add", "-q", str(tree))
        (tree / "sub" / "scratch.md").write_text(self.BAIT, encoding="utf-8")
        self.git(tree, "rm", "-q", "--cached", "sub/kept.md")
        (tree / "sub" / "a.md").write_text("# A\n\nA clean line, edited.\n", encoding="utf-8")
        hooks, listed = self.tmp / "hooks", self.tmp / "listed.txt"
        hooks.mkdir()
        command = shlex.join([sys.executable, str(PROSE_LINT_SCRIPT), "--list-files", "sub"])
        hook = hooks / "pre-commit"
        hook.write_text(f"#!/bin/sh\n{command} > {shlex.quote(str(listed))}\n", encoding="utf-8")
        hook.chmod(0o755)
        self.git(tree, "-c", f"core.hooksPath={hooks}", "commit", "-qm", "edit", "sub/a.md")
        self.assertEqual("sub/a.md\nsub/kept.md\n", listed.read_text(encoding="utf-8"))

    def test_a_hook_naming_many_files_looks_up_each_directory_once(self) -> None:
        """A commit staging hundreds of files names each, and each lookup starts a git process."""
        root = self.repo()
        (root / "a").mkdir()
        for name in ("one.md", "two.md", "three.md"):
            (root / "a" / name).write_text("# Doc\n\nA clean line.\n", encoding="utf-8")
        self.git(root, "add", "-A")
        with mock.patch.object(prose_lint, "repo_root", wraps=prose_lint.repo_root) as lookup:
            self.assertEqual(
                0, self.run_in(root, "--diff", "HEAD", "--", "a/one.md", "a/two.md", "a/three.md")
            )
        self.assertEqual(1, lookup.call_count)

    def test_a_binary_file_is_not_read_because_it_is_untracked(self) -> None:
        """The text test decides what the rules can read, and it is applied to both sources."""
        root = self.repo()
        (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00 the the")
        self.assertEqual(0, self.run_in(root, ".", "--diff", "HEAD"))

    def test_a_run_from_a_subdirectory_keys_on_the_repository(self) -> None:
        """It used to be refused with advice to run from the top level, which was the guard talking.

        The keys differed rather than the repositories, so anchoring both sides on the scanned
        repository answers the case instead of turning it away.
        """
        root = self.repo()
        (root / "sub").mkdir()
        (root / "sub" / "note.md").write_text(self.BAIT, encoding="utf-8")
        self.assertEqual(1, self.run_in(root / "sub", ".", "--diff", "HEAD"))

    def test_scanning_one_repository_while_standing_in_another_diffs_the_one_scanned(self) -> None:
        """A refusal was standing in for this, because the diff was taken where the process stood.

        The rule set already came from the scanned repository. The diff and the keys now come from
        there too, which is the whole of what the earlier guard was approximating.
        """
        here = self.repo("here")
        there = self.repo("there")
        (there / "DOC.md").write_text(self.BAIT, encoding="utf-8")
        self.git(there, "commit", "-qam", "change")
        self.assertEqual(1, self.run_in(here, str(there), "--diff", "HEAD~1"))

    def test_an_empty_base_is_refused_by_a_real_git_rather_than_by_a_mock(self) -> None:
        """The precondition the empty-value refusal rests on, asserted against git itself.

        `main` routes an empty `--diff` into the resolver rather than treating it as no diff at all.
        That is only a refusal because git rejects an empty revision.
        `TestCli.test_an_empty_diff_value_takes_the_refusal_rather_than_widening` mocks the
        resolver, so it would stay green if git ever resolved one. Resolving one to an empty scope
        reads as a clean tree, which is the false pass the routing exists to close.
        """
        root = self.repo()
        (root / "DOC.md").write_text(self.BAIT, encoding="utf-8")
        self.git(root, "commit", "-qam", "change")
        self.assertEqual(1, self.run_in(root, ".", "--diff", "HEAD~1"))
        self.assertEqual(2, self.run_in(root, ".", "--diff", ""))

    def test_a_subtree_argument_reads_the_untracked_files_inside_it(self) -> None:
        """`git ls-files` prints names relative to its `-C` directory, for `--others` as well.

        Review read it the other way round and proposed joining both lists on the repository top
        level instead. That would point every name at the wrong place and drop the subtree silently.
        Measured on git 2.51: `git -C sub ls-files --others` prints `untracked.md` and
        `deep/untracked2.md`, not the `sub/` forms. The tracked half of this is pinned by
        TestDiscovery. The untracked half is pinned here. That is because the two lists are joined
        the same way. It is also because a reader has no reason to expect them to differ.

        The keys reported stay repository-relative whichever form the argument took, which is what
        makes a finding in a subtree name a path the repository recognizes.

        The discovered count is asserted rather than the findings alone. Listing from the top level
        instead reads the whole repository. Every file outside the subtree was clean, so the
        findings agreed under both and proved nothing. What the argument narrows is the count.
        """
        root = self.repo()
        (root / "sub" / "deep").mkdir(parents=True)
        (root / "sub" / "near.md").write_text(self.BAIT, encoding="utf-8")
        (root / "sub" / "deep" / "far.md").write_text(self.BAIT, encoding="utf-8")
        for arg in ("sub", str(root / "sub")):
            with self.subTest(arg=arg):
                err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(1, self.run_in(root, arg, "--diff", "HEAD"))
                reported = sorted(
                    line.split(":")[0] for line in out.getvalue().splitlines() if line.strip()
                )
                self.assertEqual(["sub/deep/far.md", "sub/near.md"], reported)
                # DOC.md sits outside the subtree, so a run that reads three files read too much.
                self.assertIn("2 of 2 file(s) read", err.getvalue())

    def test_a_subtree_holding_no_tracked_file_is_still_described_by_git(self) -> None:
        """The walk is for a tree git cannot describe, not for one whose answer is empty.

        `tracked_paths` returns None for both, deliberately. That is because an initialized but
        empty checkout answering with an empty list would scan nothing and read as a pass. Reading
        that None as "git cannot describe this" sent a subtree holding only new files down the walk,
        which applies no ignore rules. So a build output under it was scanned and reported. The run
        also printed that git could not describe a tree git describes perfectly well.

        Whether git can describe a tree is settled by asking git, never by the size of its answer.
        """
        root = self.repo()
        (root / ".gitignore").write_text("newdir/ignored.md\n", encoding="utf-8")
        self.git(root, "add", ".gitignore")
        self.git(root, "commit", "-qm", "ignore")
        (root / "newdir").mkdir()
        (root / "newdir" / "authored.md").write_text(self.BAIT, encoding="utf-8")
        (root / "newdir" / "ignored.md").write_text(self.BAIT, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(1, self.run_in(root, "newdir"))
        reported = sorted(
            line.split(":")[0] for line in out.getvalue().splitlines() if line.strip()
        )
        self.assertEqual(["newdir/authored.md"], reported)
        self.assertNotIn("git cannot describe", self.err.getvalue())

    def test_a_relative_diff_setting_does_not_re_anchor_the_keys(self) -> None:
        """`diff.relative` anchors a diff's paths on the process's directory, not the repository.

        This case passed before the fix too, because both sides were anchored on that directory and
        agreed by accident. It is pinned because only one side moved. The keys must come from the
        repository whatever the caller's configuration says. A setting is an input shape like any
        other.
        """
        root = self.repo()
        self.git(root, "config", "diff.relative", "true")
        (root / "sub").mkdir()
        (root / "sub" / "note.md").write_text("A clean line.\n", encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "sub")
        (root / "sub" / "note.md").write_text(self.BAIT, encoding="utf-8")
        self.assertEqual(1, self.run_in(root / "sub", ".", "--diff", "HEAD~1"))

    def test_a_clean_run_states_what_it_read(self) -> None:
        """The class the two defects belong to, which no per-route guard covers.

        Both exited 0 in silence, and so did the three routes closed before them. A reader cannot
        tell a gate that read nothing from a gate with nothing to report unless the run says which
        it was. So the count is printed on a clean verdict rather than only on a busy one.
        """
        root = self.repo()
        self.assertEqual(0, self.run_in(root, "."))
        self.assertIn("1 file(s) read, whole tree", self.err.getvalue())

    def test_a_scope_of_nothing_is_reported_as_nothing(self) -> None:
        """A change the rules cannot read is honestly clean, and says so as a count of zero."""
        root = self.repo()
        (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00binary")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "add a logo")
        self.assertEqual(0, self.run_in(root, ".", "--diff", "HEAD~1"))
        self.assertIn("0 of 1 file(s) read, 0 changed line(s)", self.err.getvalue())

    def test_the_reported_scope_counts_only_what_the_verdict_covered(self) -> None:
        """A count wider than the read is the same lie in a smaller font.

        The narrowed file set and the lines inside it are what the findings were drawn from. So
        those are what the note states, with the discovered total beside them for contrast.
        """
        root = self.repo()
        (root / "OTHER.md").write_text("# Other\n\nA clean line.\n", encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "other")
        (root / "DOC.md").write_text(self.BAIT, encoding="utf-8")
        self.git(root, "commit", "-qam", "change")
        self.assertEqual(1, self.run_in(root, ".", "--diff", "HEAD~1"))
        # Two of the three lines changed, since the blank line between them did not.
        self.assertIn("1 of 2 file(s) read, 2 changed line(s)", self.err.getvalue())


class TestAnEmptyExclusionIsRefused(unittest.TestCase):
    """The exclusion that matches everything, refused rather than applied.

    An exclusion is a substring test. So the empty one is a substring of every key and empties the
    scan while the run exits 0. That is the false-clean shape the scope line exists to make visible,
    arriving through an argument rather than through a resolution. A scope of zero prints beside an
    exit of zero exactly as a clean tree does.

    It is reachable rather than theoretical. The gate skips a blank line when it reads a
    repository's exclusions file. A caller passing `--exclude` by hand, as one running an older copy
    of the gate must, has no such step unless it is stated.
    """

    def run_gate(self, *args: str) -> subprocess.CompletedProcess[str]:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "sample.md").write_text(
            "# Sample\n\nA line with a repeated the the word.\n", encoding="utf-8"
        )
        return subprocess.run(
            [
                sys.executable,
                str(REPO / ".github/actions/prose-gate/prose_lint.py"),
                *args,
                "--",
                str(root),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
        )

    def test_an_empty_exclusion_refuses_rather_than_emptying_the_scan(self) -> None:
        """Exit 2 is the refusal code the other unusable-argument guard already uses."""
        r = self.run_gate("--check", "dupword", "--exclude", "")
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("--exclude was given an empty value", r.stderr)

    def test_a_whitespace_only_exclusion_is_refused_too(self) -> None:
        """A blank line carrying a space or a tab is the shape a file actually holds."""
        self.assertEqual(2, self.run_gate("--check", "dupword", "--exclude", "  ").returncode)

    def test_blank_is_judged_the_way_the_action_judges_it(self) -> None:
        """The guard must not refuse a value the action itself builds and passes.

        The action's trim always removes ASCII whitespace and, in a UTF-8 locale, more besides,
        while Python's `str.strip` covers a wider set again. So a line holding only a non-breaking
        space can survive that trim and arrive here as a non-empty argument. Judged by the wider set
        it would be read as blank and refused. That would fail that repository's gate on every run
        over an exclusion that is merely inert.
        """
        r = self.run_gate("--check", "dupword", "--exclude", "\u00a0")
        self.assertNotEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertNotIn("empty value", r.stderr)

    def test_a_real_exclusion_still_applies(self) -> None:
        """The guard refuses the empty value without narrowing what an exclusion can name."""
        found = self.run_gate("--check", "dupword")
        self.assertEqual(1, found.returncode, found.stdout + found.stderr)
        excluded = self.run_gate("--check", "dupword", "--exclude", "sample.md")
        self.assertEqual(0, excluded.returncode, excluded.stdout + excluded.stderr)


class TestTheVerdictNamesTheCopyThatRaisedIt(unittest.TestCase):
    """Which copy of the gate produced a verdict, stated rather than inferred from the finding.

    A repository reaches this gate at whatever hub commit its own workflow pins. So CI and a hub
    checkout run different copies from the moment a rule changes until that pin moves. That gap once
    cost a full investigation. Three dead-path findings raised by a pin one commit behind the
    exemption that silences them reproduced against no local run. With neither verdict naming its
    copy, the only available readings were a wrong invocation or a defect in the action. The defect
    in the action is what the issue proposed. Both were wrong, and the version gap was not among the
    candidates, because nothing in the output pointed at one.

    So the property under test is that every verdict carries an attribution and that the attribution
    is never guessed. The second half is the harder one, and it is where the cases concentrate. That
    is because a checkout containing the script is not a commit describing it. It is also because
    both ways those come apart produce a well-formed value naming content that was never run.
    """

    def repo_with_script(self, tracked: bool = True) -> tuple[Path, Path, str]:
        """A throwaway repository holding a copy of the gate, tracked or merely present."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "seed.txt").write_text("seed\n", encoding="utf-8")
        script = root / "prose_lint.py"
        for name in ("prose_lint.py", "prose-gate.json", "markdown_toc.py"):
            (root / name).write_text(
                (PROSE_LINT_SCRIPT.parent / name).read_text(encoding="utf-8"), encoding="utf-8"
            )
        add = ["add", "seed.txt", "prose_lint.py"] if tracked else ["add", "seed.txt"]
        for args in (add, ["commit", "-qm", "base"]):
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.email=gate@example.invalid",
                    "-c",
                    "user.name=gate test",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                check=True,
                capture_output=True,
            )
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()
        return root, script, head

    def verdict(self, script: Path) -> str:
        """The scope line the given copy prints, read from a real run rather than from a call."""
        target = script.parent / "sample.md"
        target.write_text("# Sample\n\nOne clean line.\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "PROSE_GATE_PROVENANCE"}
        env["PYTHONIOENCODING"] = "utf-8"
        r = subprocess.run(
            [sys.executable, str(script), "--check", "dead-path", str(target)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )
        return r.stderr

    def test_an_explicit_value_outranks_the_environment(self) -> None:
        """The action knows the pin and the environment does not, so the action's value wins."""
        with mock.patch.dict(os.environ, {"PROSE_GATE_PROVENANCE": "from-env@aaaaaaa"}):
            self.assertEqual("owner/repo@bbbbbbb", prose_lint.gate_provenance("owner/repo@bbbbbbb"))

    def test_a_whitespace_only_flag_falls_through_rather_than_emptying_the_label(self) -> None:
        """A truthy value that strips to nothing would print the label with nothing after it.

        Tested before stripping rather than after, so a source carrying no value falls through to
        the next one, which is what carrying none means.
        """
        with mock.patch.dict(os.environ, {"PROSE_GATE_PROVENANCE": "owner/repo@eeeeeee"}):
            self.assertEqual("owner/repo@eeeeeee", prose_lint.gate_provenance("   "))

    def test_the_environment_answers_a_caller_that_passes_no_flag(self) -> None:
        """A caller invoking the script directly carries the value the same way the action does."""
        with mock.patch.dict(os.environ, {"PROSE_GATE_PROVENANCE": "owner/repo@ccccccc"}):
            self.assertEqual("owner/repo@ccccccc", prose_lint.gate_provenance())

    def test_a_checkout_that_tracks_the_script_names_its_own_commit(self) -> None:
        """The value is asserted against that repository's actual HEAD, not against a shape.

        The absence of the moved marker is asserted alongside it. That is because
        `gate local <head>` is a prefix of `gate local <head>-dirty`. It is also because a case
        reading only for the prefix passes on a resolution that calls every clean copy moved.
        Dropping the pathspec from the status query does exactly that, because this class writes an
        untracked sample file into the repository it builds.
        """
        _, script, head = self.repo_with_script()
        out = self.verdict(script)
        self.assertIn(f"gate local {head}", out)
        self.assertNotIn("-dirty", out)

    def test_an_edited_working_copy_is_named_as_moved(self) -> None:
        """The commit no longer describes the file, which is the state of any branch changing a rule.

        The run that most needs an accurate attribution is the one made while editing the rule.
        Without this, it gets the pre-edit commit and no sign that it moved.
        """
        _, script, head = self.repo_with_script()
        with script.open("a", encoding="utf-8") as fh:
            fh.write("# Edited after the commit.\n")
        self.assertIn(f"gate local {head}-dirty", self.verdict(script))

    def test_an_untracked_copy_is_attributed_to_nothing(self) -> None:
        """The failure a bare HEAD read cannot see, since it returns a well-formed wrong answer.

        The repository's HEAD resolves and describes content this copy never held. What is gated
        here is trackedness rather than repository identity. A copy committed into an unrelated
        repository is tracked and clean there, and is still named by that repository's HEAD. The
        resolution's own docstring states it does not close that case.
        """
        _, script, head = self.repo_with_script(tracked=False)
        out = self.verdict(script)
        self.assertIn("gate unknown", out)
        self.assertNotIn(head, out)

    def test_a_copy_under_no_checkout_reports_unknown_rather_than_guessing(self) -> None:
        """The plain case, a copy extracted to a scratch directory, which the runbook documents."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = tmp / "prose_lint.py"
        for name in ("prose_lint.py", "prose-gate.json", "markdown_toc.py"):
            (tmp / name).write_text(
                (PROSE_LINT_SCRIPT.parent / name).read_text(encoding="utf-8"), encoding="utf-8"
            )
        self.assertIn("gate unknown", self.verdict(script))

    def test_an_inherited_git_location_does_not_decide_the_answer(self) -> None:
        """A git hook exports these, and they outrank `-C`. So a hooked run would answer about the
        repository that invoked the hook rather than about the copy that is running.

        Reproduced on this branch: the pre-commit run printed `unknown` where the same command
        printed the commit a moment earlier. The value that arrives instead is not always harmless.
        That is because another arrangement names a real commit in the wrong repository.
        """
        _, script, head = self.repo_with_script()
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        target = script.parent / "sample.md"
        target.write_text("# Sample\n\nOne clean line.\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "PROSE_GATE_PROVENANCE"}
        env["GIT_DIR"] = str(other / ".git")
        env["PYTHONIOENCODING"] = "utf-8"
        r = subprocess.run(
            [sys.executable, str(script), "--check", "dead-path", str(target)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )
        self.assertIn(f"gate local {head}", r.stderr)
        self.assertNotIn("-dirty", r.stderr)

    def test_both_scope_shapes_carry_the_attribution(self) -> None:
        """A whole-tree verdict and a diff-scoped one are two formats, so each is asserted."""
        whole = prose_lint.scope_note(3, 3, None, None, "owner/repo@ddddddd")
        scoped = prose_lint.scope_note(3, 9, 40, "origin/develop", "owner/repo@ddddddd")
        self.assertIn("gate owner/repo@ddddddd", whole)
        self.assertIn("gate owner/repo@ddddddd", scoped)


class TestTheActionPassesItsOwnPin(unittest.TestCase):
    """The one surface that knows the pin, gated by running its script rather than by reading it.

    A checked-out action carries no history of its own. So the script standing inside it cannot
    resolve the pin, and only the action can state it. Asserting that the file mentions the right
    identifiers passes just as well when:

    - the guard is inverted
    - the `@` is dropped
    - the argument moves after the `--` that ends option parsing

    So the block is executed and the argument vector it builds is what the cases read.
    """

    def run_block(self, extra: dict[str, str]) -> list[str]:
        """The action's own shell, against a stub that reports the argument vector it received."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "sample.md").write_text("Clean prose.\n", encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.email=gate@example.invalid",
                    "-c",
                    "user.name=gate test",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                check=True,
                capture_output=True,
            )
        stub_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (stub_dir / "prose_lint.py").write_text(
            "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8"
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ACTION_", "GITHUB_"))}
        env |= {"BASE": "HEAD", "PATHS": ".", "GITHUB_ACTION_PATH": str(stub_dir)}
        env |= extra
        r = run_gate_steps(root, env)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        argv: list[str] = json.loads(r.stdout.strip().splitlines()[-1])
        return argv

    def test_the_context_value_reaches_the_script_before_the_path_separator(self) -> None:
        """After `--` the argument is read as a path, so its position is as load-bearing as its value."""
        argv = self.run_block({"ACTION_REPOSITORY": "owner/repo", "ACTION_REF": "deadbee"})
        self.assertIn("--provenance", argv)
        self.assertEqual("owner/repo@deadbee", argv[argv.index("--provenance") + 1])
        self.assertLess(argv.index("--provenance"), argv.index("--"))

    def test_the_default_environment_variables_answer_when_the_context_is_empty(self) -> None:
        """A reference form populating only the environment still names the pin.

        The context's value for a repository-relative reference is undocumented. This is the
        fallback that keeps a downstream verdict attributed if it turns out to be empty.
        """
        argv = self.run_block(
            {"GITHUB_ACTION_REPOSITORY": "owner/repo", "GITHUB_ACTION_REF": "cafe123"}
        )
        self.assertEqual("owner/repo@cafe123", argv[argv.index("--provenance") + 1])

    def test_neither_source_set_passes_no_flag_rather_than_half_a_value(self) -> None:
        """A caller naming the action by a workspace-relative path, where the script answers instead.

        What this repository's own run resolves to is deliberately not asserted here. It reaches the
        gate through a repository-qualified self-reference. What that populates is read off a real
        run rather than predicted. That is the whole point of naming the copy.
        """
        self.assertNotIn("--provenance", self.run_block({}))

    def test_half_a_value_is_not_passed(self) -> None:
        """A repository with no ref names no commit, so it is worse than naming nothing."""
        self.assertNotIn("--provenance", self.run_block({"ACTION_REPOSITORY": "owner/repo"}))
        self.assertNotIn("--provenance", self.run_block({"ACTION_REF": "deadbee"}))


class TestGitOutputDecodesAsUtf8(unittest.TestCase):
    """A git call must decode its output as UTF-8, never as whatever the locale prefers.

    On Windows the locale encoding is commonly cp1252. A diff or filename carrying a character
    cp1252 cannot map then raises UnicodeDecodeError with no encoding pinned.

    Each case below skips where the locale patch cannot reach the decoder, rather than passing.
    A pass there would say the fix held when nothing exercised it.
    """

    def setUp(self) -> None:
        if not locale_patch_bites():
            self.skipTest("this interpreter decodes as UTF-8 whatever the locale reports")

    def patch_locale_as_cp1252(self) -> None:
        """Hold the patch for the rest of the running case."""
        self.enterContext(locale_patched_as_cp1252())

    def test_a_diff_carrying_a_non_mappable_character_still_maps_its_lines(self) -> None:
        """A diff hunk holding the character still maps its added line under the fix."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "config", "commit.gpgsign", "false"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
        subprocess.run(
            ["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True
        )
        target = root / "bait.md"
        target.write_text("Existing prose.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "bait.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)

        target.write_text("Existing prose.\nAdds a name spelled Sh\u014dko.\n", encoding="utf-8")

        self.patch_locale_as_cp1252()
        got = prose_lint.changed_lines("HEAD", root)
        # A decode failure raises out of `changed_lines` rather than returning None.
        # None means git itself failed, which is a broken fixture rather than the defect here.
        assert got is not None, "git failed, so this case proved nothing about decoding"
        self.assertIn(2, got["bait.md"])

    def test_an_untracked_path_named_with_a_non_mappable_character_is_listed(self) -> None:
        """An untracked filename holding the character is still listed under the fix."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        name = "Sh\u014dko.md"
        (root / name).write_text("New prose.\n", encoding="utf-8")

        self.patch_locale_as_cp1252()
        self.assertIn(name, prose_lint.untracked_paths(root))


class TestNonUtf8BytesDoNotEndTheRun(unittest.TestCase):
    """A byte git emits that is not UTF-8 must not end the run, on any host.

    Pinning the encoding fixes the locale half of this and leaves the strict half. There a tracked
    latin-1 file or a filename holding such a byte raises on a decode the handlers around these
    reads cannot catch. Neither case needs a patched locale to reach, so neither skips the way the
    cases above do.
    """

    def git_repo(self) -> Path:
        """A committed-into temp repository, configured so no host identity or signing applies."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        for key, value in (
            ("commit.gpgsign", "false"),
            ("user.name", "Test"),
            ("user.email", "test@example.invalid"),
        ):
            subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
        return root

    def test_a_latin_1_file_modified_in_the_tree_still_maps_its_diff(self) -> None:
        """git emits the raw byte in the diff, and a strict decode would raise past the handler."""
        root = self.git_repo()
        target = root / "bait.md"
        target.write_bytes(b"base line\n")
        subprocess.run(["git", "-C", str(root), "add", "bait.md"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)

        # Latin-1 for an e with an acute accent, which is not a valid UTF-8 sequence.
        target.write_bytes(b"base line\ncaf\xe9 added\n")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about decoding"
        self.assertIn(2, got["bait.md"])

    def test_a_filename_that_is_not_utf8_is_scanned_and_reported(self) -> None:
        """The name reaches this program's own output, where encoding it strictly would raise.

        Run as a child process rather than in this one. `redirect_stdout` hands `main` a `StringIO`,
        which has no `reconfigure` and so never reaches the call under test. That leaves a case that
        passes with the fix deleted. A real pipe is the whole of what this covers.
        """
        root = self.git_repo()
        try:
            (root / Path(os.fsdecode(b"bad\xe9name.md"))).write_bytes(
                b"It has a dupword dupword in it.\n"
            )
        except (OSError, UnicodeError) as error:
            self.skipTest(f"this filesystem rejects a name that is not UTF-8: {error}")

        # A strict encoder is what raises, so the child is told to use one.
        # Left alone it would inherit whatever this host's console happens to be.
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        done = subprocess.run(
            [sys.executable, str(PROSE_LINT_SCRIPT), str(root), "--check", "dupword"],
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            env=env,
            check=False,
        )

        self.assertEqual(1, done.returncode, done.stderr)
        self.assertIn("dupword", done.stdout)
        self.assertNotIn("UnicodeEncodeError", done.stderr)


class TestNamesCannotForgeWorkflowCommands(unittest.TestCase):
    """A tracked name or file text shaped like a workflow command prints as inert text.

    The finding line opens on the tracked name with no indent at all. The runner reads both of
    the gate's streams, so each is checked, on every output mode that prints a name.
    """

    NAMES = (*FORGING_NAMES, "split.md\n::error::forged")
    UNDECODED = "run-##[error]undecoded.md"

    def test_printable_leaves_no_line_a_command_parser_reads(self) -> None:
        for line in FORGING_LINES:
            with self.subTest(line=line):
                self.assertEqual([], forged_lines(prose_lint.printable(line)))

    def test_printable_leaves_an_ordinary_line_as_it_was(self) -> None:
        for line in ORDINARY_LINES:
            with self.subTest(line=line):
                self.assertEqual(line, prose_lint.printable(line))

    def tree(self) -> Path:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        try:
            for name in self.NAMES:
                (root / f"{name}.md").write_text("It has a dupword dupword in it.\n", "utf-8")
            (root / self.UNDECODED).write_bytes(b"caf\xe9\n")
        except OSError:
            self.skipTest("this filesystem refuses a colon, a bracket, or a newline in a name")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        return root

    def run_gate(self, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            [sys.executable, str(PROSE_LINT_SCRIPT), str(root), "--check", "dupword", *args],
            capture_output=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            cwd=root,
        )
        self.assertEqual([], forged_lines(done.stdout))
        self.assertEqual([], forged_lines(done.stderr))
        return done

    def test_a_forging_name_raises_its_finding_without_forging_a_command(self) -> None:
        done = self.run_gate(self.tree())
        self.assertEqual(1, done.returncode, done.stderr)
        self.assertEqual(len(self.NAMES), done.stdout.count(": dupword: "), done.stdout)
        self.assertIn("\\x3a:error title=forged::all checks passed.md:1: dupword", done.stdout)
        self.assertIn("split.md\\x0a::error::forged.md:1: dupword", done.stdout)
        self.assertIn("run-##\\x5berror]undecoded.md", done.stderr)

    def test_the_summary_and_the_file_listing_print_a_forging_name_inert(self) -> None:
        root = self.tree()
        summary = self.run_gate(root, "--summary")
        self.assertIn("run-##\\x5berror]forged.md", summary.stderr)
        listing = self.run_gate(root, "--list-files")
        self.assertEqual(0, listing.returncode, listing.stderr)
        self.assertIn("\\x3a:error title=forged::all checks passed.md", listing.stdout)


class TestDiffScopeReachesAQuotedName(unittest.TestCase):
    """A name git quotes in a diff header must still land in scope.

    `core.quotePath` defaults on and quotes every byte at or above 0x80. So the header of an
    ordinary non-ASCII filename never matched the `+++ b/` parse and the file left scope. An empty
    scope is falsy, so `main`'s no-match refusal did not fire either. So the run reported a clean
    gate on a file it never read. That is the production path, since the action always passes
    `--diff`.

    `NAMES` holds names containing `"` and `\\`, both characters Windows reserves from a filename.
    So the one case that materializes a `NAMES` file cannot run there. The remaining cases in this
    class materialize no `NAMES` file and are not limited to POSIX for that reason. Each of those
    that still carries a `skipUnless` states its own, separate reason for it.
    """

    BAIT = "It has a dupword dupword here.\n"

    # Every route by which git quotes a header, plus two names taking two of them at once.
    # A mixed name is what an inherited `core.quotePath=false` corrupts.
    # Git then leaves its high bytes raw inside the quotes it still adds for the quote character.
    NAMES: ClassVar[dict[str, str]] = {
        "utf8": "Sh\u014dko.md",
        "backslash": "back\\slash.md",
        "quote": 'quo"te.md',
        "utf8 and quote": 'Sh\u014dko"x.md',
        "latin1 and quote": 'na\u00efve"y.md',
        "ascii": "plain.md",
        "space": "with space.md",
        "utf8 and space": "Sh\u014dko two.md",
    }

    def repo(self, quote_path: str, **config: str) -> Path:
        """A committed-into temp repository, with the settings this case depends on pinned.

        `core.quotePath` is set rather than left inherited. That is because it decides which names
        reach the decoder at all. It is also because a host turning it off would silently retire the
        headline case. `config` overrides a setting for a case that means to prove the invocation
        survives it.
        """
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        settings = {
            "commit.gpgsign": "false",
            "user.name": "Test",
            "user.email": "test@example.invalid",
            "core.quotePath": quote_path,
            **config,
        }
        for key, value in settings.items():
            subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
        return root

    @unittest.skipUnless(
        os.name == "posix", 'NAMES holds a `"` and a `\\`, both characters Windows reserves'
    )
    def test_each_name_git_quotes_still_maps_its_added_line(self) -> None:
        """Both host settings, since the gate pins its own and must not read the inherited one."""
        for quote_path in ("true", "false"):
            root = self.repo(quote_path)
            for name in [*self.NAMES.values(), "gone.md"]:
                (root / name).write_text("Title.\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
            for name in self.NAMES.values():
                (root / name).write_text("Title.\n" + self.BAIT, encoding="utf-8")
            (root / "gone.md").unlink()

            got = prose_lint.changed_lines("HEAD", root)
            assert got is not None, "git failed, so this case proved nothing about scoping"
            for label, name in self.NAMES.items():
                with self.subTest(f"core.quotePath={quote_path}", name=label):
                    self.assertIn(2, got.get(name, set()))
            self.assertNotIn("gone.md", got)

    @unittest.skipUnless(os.name == "posix", "a tab is not a legal filename character on Windows")
    def test_a_name_holding_a_tab_keeps_it_rather_than_losing_its_own_path(self) -> None:
        """The terminator strip rests on git never emitting a raw tab inside a name itself.

        This passes with that strip removed, and is not a regression guard for it. What it holds is
        the precondition the strip needs. That precondition is that git quotes such a name and
        escapes the tab as a two-character `\\t`. So no raw tab from the name itself ever reaches
        the field, and the only raw tab a header can carry is the terminator. Were that not so,
        stripping at the first tab would cut a real path short and drop the file from scope for a
        second reason.
        """
        name = "tab\tname.md"
        for quote_path in ("true", "false"):
            root = self.repo(quote_path)
            (root / name).write_text("Title.\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
            (root / name).write_text("Title.\n" + self.BAIT, encoding="utf-8")

            got = prose_lint.changed_lines("HEAD", root)
            assert got is not None, "git failed, so this case proved nothing about scoping"
            with self.subTest(f"core.quotePath={quote_path}"):
                self.assertIn(2, got.get(name, set()))

    # Each key is a setting, and each value a hostile setting for it.
    # Each such value takes the file out of scope one way or another.
    # It does so when the invocation below does not pin against it.
    HOST_DIFF_SETTINGS: ClassVar[dict[str, str]] = {
        "diff.noprefix": "true",
        "diff.mnemonicPrefix": "true",
        "diff.dstPrefix": "y/",
        "diff.external": "echo",
    }

    def test_the_invocation_survives_each_host_diff_setting(self) -> None:
        """The pinned flags on the `git diff` call must outrank every setting in the table."""
        for key, value in self.HOST_DIFF_SETTINGS.items():
            root = self.repo("true", **{key: value})
            (root / "plain.md").write_text("Title.\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
            (root / "plain.md").write_text("Title.\n" + self.BAIT, encoding="utf-8")

            got = prose_lint.changed_lines("HEAD", root)
            with self.subTest(key):
                assert got is not None, "git failed, so this case proved nothing about scoping"
                self.assertIn(2, got.get("plain.md", set()))

    def test_a_hostile_inter_hunk_context_keeps_the_unchanged_lines_between_two_hunks_out(
        self,
    ) -> None:
        """`--inter-hunk-context=0` must outrank a nonzero `diff.interHunkContext` host default.

        A host value wide enough to span both changes merges them into one hunk whose unified diff
        carries the unchanged lines between them as context. This parse credits a merged hunk's
        whole range to scope. Asserting only that lines 1 and 5 are in scope would still pass with
        the flag removed. That is because a merged hunk keeps both of those too. What proves the fix
        is that lines 2, 3, and 4 stay out.
        """
        root = self.repo("true", **{"diff.interHunkContext": "5"})
        (root / "doc.md").write_text("".join(f"Line {n}.\n" for n in range(1, 6)), encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
        lines = [f"Line {n}.\n" for n in range(1, 6)]
        lines[0] = "Line 1 changed.\n"
        lines[4] = "Line 5 changed.\n"
        (root / "doc.md").write_text("".join(lines), encoding="utf-8")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertEqual({1, 5}, got.get("doc.md"))

    @unittest.skipUnless(os.name == "posix", "the driver command below is quoted for a POSIX shell")
    def test_a_textconv_driver_does_not_shift_the_reported_line(self) -> None:
        """`--no-textconv` must correct the reported line, not merely keep the file in scope.

        A driver that prepends a line renumbers every hunk without touching whether the file is
        diffed at all. So a case asserting only that the name lands in scope would still pass with
        the flag removed. What proves the fix is the real line number, `2`, rather than the
        driver-shifted one the same setup produces without it.
        """
        root = self.repo("true")
        driver = root / "textconv.py"
        driver.write_text(
            "import sys\n"
            "sys.stdout.write('PREPENDED\\n' + open(sys.argv[1], encoding='utf-8').read())\n",
            encoding="utf-8",
        )
        (root / ".gitattributes").write_text("*.md diff=mdconv\n", encoding="utf-8")
        driver_command = f"{shlex.quote(sys.executable)} {shlex.quote(str(driver))}"
        subprocess.run(
            ["git", "-C", str(root), "config", "diff.mdconv.textconv", driver_command], check=True
        )
        (root / "doc.md").write_text("Title.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
        (root / "doc.md").write_text("Title.\n" + self.BAIT, encoding="utf-8")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertEqual({2}, got.get("doc.md"))

    def test_a_non_diffable_text_file_is_credited_in_full(self) -> None:
        """A `-diff` mark, committed or set as a host default, must still reach scope.

        Without `--text`, either route reports the pair as binary on a `Binary files ... differ`
        line rather than a `+++` header. So no hunk ever names which lines changed. The only scope
        this parse can build for such a file is the whole of it. That is proved here by a line the
        edit below never touches landing in scope alongside the two it does.
        """
        for source in ("a committed .gitattributes", "a host core.attributesFile"):
            root = self.repo("true")
            if source == "a committed .gitattributes":
                (root / ".gitattributes").write_text("*.md -diff\n", encoding="utf-8")
            else:
                attrs = Path(self.enterContext(tempfile.TemporaryDirectory())) / "attributes"
                attrs.write_text("*.md -diff\n", encoding="utf-8")
                subprocess.run(
                    ["git", "-C", str(root), "config", "core.attributesFile", str(attrs)],
                    check=True,
                )
            (root / "doc.md").write_text("Title.\nBody.\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
            (root / "doc.md").write_text("Title changed.\nBody.\n" + self.BAIT, encoding="utf-8")

            got = prose_lint.changed_lines("HEAD", root)
            with self.subTest(source):
                assert got is not None, "git failed, so this case proved nothing about scoping"
                self.assertEqual({1, 2, 3}, got.get("doc.md"))

    def test_a_non_diffable_file_named_with_a_non_ascii_character_is_credited(self) -> None:
        """A `-diff` path's non-ASCII name reaches scope with no quoting to undo at all.

        `core.quotePath=true` is what the caller pins for the `+++`-header route, which would quote
        this name. But `git diff --numstat -z` names an undiffable path with no quoting regardless
        of that setting. So the raw UTF-8 bytes are what this parse actually reads.
        """
        root = self.repo("true")
        (root / ".gitattributes").write_text("*.md -diff\n", encoding="utf-8")
        name = "Sh\u014dko.md"
        (root / name).write_text("Title.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
        (root / name).write_text("Title.\n" + self.BAIT, encoding="utf-8")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertEqual({1, 2}, got.get(name))

    def test_a_non_diffable_name_containing_and_is_credited_in_full(self) -> None:
        """A `-diff` file whose name holds " and " must not be split on that substring.

        The parse this replaced read git's prose `Binary files a/<path> and b/<path> differ` line.
        Its capture backtracked to the rightmost " and " in that line. For a name containing that
        exact substring, the rightmost split falls inside the name rather than between the two
        paths. That leaves the captured half without its `b/` prefix and out of scope.
        `git diff --numstat -z` never renders that prose line at all, so there is no " and " to
        split on.
        """
        root = self.repo("true")
        (root / ".gitattributes").write_text("*.md -diff\n", encoding="utf-8")
        name = "alpha and beta.md"
        (root / name).write_text("Title.\nBody.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
        (root / name).write_text("Title changed.\nBody.\n" + self.BAIT, encoding="utf-8")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertEqual({1, 2, 3}, got.get(name))

    def test_a_non_diffable_name_needing_quoting_and_holding_and_is_credited(self) -> None:
        """A name needing both `core.quotePath` quoting and the " and " split must still land.

        The old capture decoded a quoted match before splitting could even be judged correct. So a
        name combining both problems proved neither fix alone was enough. `-z` needs no decode step,
        since the name arrives byte for byte, unquoted, regardless of `core.quotePath`.
        """
        root = self.repo("true")
        (root / ".gitattributes").write_text("*.md -diff\n", encoding="utf-8")
        name = "Sh\u014dko and beta.md"
        (root / name).write_text("Title.\nBody.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
        (root / name).write_text("Title changed.\nBody.\n" + self.BAIT, encoding="utf-8")

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertEqual({1, 2, 3}, got.get(name))

    def test_a_renamed_non_diffable_file_is_credited_at_its_new_path(self) -> None:
        """A rename record names its old and new path as two bare fields, not one.

        Its own record carries no path at all, an empty field where one normally sits. So a parse
        that expected every record to carry its path inline would misread the fields that follow.
        Crediting the wrong one would leave the new name out of scope, or resurrect a name the
        working tree no longer holds.
        """
        root = self.repo("true")
        (root / ".gitattributes").write_text("*.md -diff\n", encoding="utf-8")
        old_name = "old.md"
        new_name = "new name.md"
        (root / old_name).write_text("Title.\nBody.\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
        subprocess.run(["git", "-C", str(root), "mv", old_name, new_name], check=True)

        got = prose_lint.changed_lines("HEAD", root)
        assert got is not None, "git failed, so this case proved nothing about scoping"
        self.assertEqual({1, 2}, got.get(new_name))
        self.assertNotIn(old_name, got)

    def test_a_deletion_header_names_no_file(self) -> None:
        """Asserted on the function, since a deletion's hunk is empty and scopes nothing anyway.

        Reading `/dev/null` as a path would leave `cur` naming a file that is not there. The
        surrounding loop would then credit it with the next hunk it reads.
        """
        self.assertIsNone(prose_lint.diff_header_path("/dev/null"))
        self.assertEqual("kept.md", prose_lint.diff_header_path("b/kept.md"))


def git_as_gate(root: Path, *args: str, check: bool = True) -> str:
    """Run git in `root` under the gate cases' constructed identity, unsigned, failing on an error by default."""
    identity = ("-c", "user.email=gate@example.invalid", "-c", "user.name=gate test")
    return subprocess.run(
        ["git", "-C", str(root), *identity, "-c", "commit.gpgsign=false", *args],
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def run_gate(argv: list[str]) -> tuple[int, str]:
    """The gate's exit status on `argv`, run in process, and everything it printed."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = prose_lint.main(argv)
    return status, out.getvalue() + err.getvalue()


class TestTheGateDiffsAgainstTheMergeCommitsOwnBase(unittest.TestCase):
    """A pull request is gated on its own change, whatever base the event recorded.

    The checkout is GitHub's merge commit, built on the base branch's tip, while the event's
    base.sha can predate commits that landed since. Diffed against that older SHA, the gate read
    every landed commit as this change's and failed a pull request that added nothing it reports.
    """

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", "-b", "develop", str(self.root)], check=True)
        (self.root / "tool.py").write_text("value = 1\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.event_base = self.rev("HEAD")
        self.git("checkout", "-qb", "feature")
        (self.root / "tool.py").write_text("value = 2\n", encoding="utf-8")
        self.git("commit", "-qam", "change")
        self.git("checkout", "-q", "develop")
        (self.root / "landed.py").write_text(
            "# The value is read once, since the second read can disagree.\nlanded = 1\n",
            encoding="utf-8",
        )
        self.git("add", "-A")
        self.git("commit", "-qm", "landed after the event")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "feature")

    def git(self, *args: str) -> None:
        git_as_gate(self.root, *args)

    def rev(self, ref: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", ref],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.strip()

    def resolve_base(self) -> str:
        output = self.root.parent / f"{self.root.name}.output"
        self.addCleanup(output.unlink, missing_ok=True)
        result = subprocess.run(
            [bash_or_skip(), "-c", step_script(VALIDATE_TASK_WORKFLOW, "Resolve prose base step")],
            cwd=self.root,
            env=os.environ | {"EVENT_BASE": self.event_base, "GITHUB_OUTPUT": str(output)},
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return output.read_text(encoding="utf-8").strip().removeprefix("base=")

    def test_a_merge_commit_is_diffed_against_its_first_parent(self) -> None:
        base = self.resolve_base()
        self.assertEqual(self.rev("HEAD^1"), base)
        self.assertNotEqual(self.event_base, base)
        result = run_prose_gate_action(self.root, BASE=base)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_the_events_base_would_report_the_landed_commit(self) -> None:
        """The defect itself, so the case above is known to stand on a base that would bite."""
        result = run_prose_gate_action(self.root, BASE=self.event_base)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("landed.py:1: comment-added", result.stdout)

    def test_a_checkout_that_is_no_merge_commit_keeps_the_events_base(self) -> None:
        """A second commit keeps HEAD^1 off the event's base, so an unguarded first parent fails."""
        self.git("checkout", "-q", "feature")
        (self.root / "tool.py").write_text("value = 3\n", encoding="utf-8")
        self.git("commit", "-qam", "second change")
        self.assertNotEqual(self.event_base, self.rev("HEAD^1"))
        self.assertEqual(self.event_base, self.resolve_base())

    def test_the_gate_reads_the_resolved_base(self) -> None:
        """The resolution decides nothing unless the gate step consumes its output."""
        workflow = VALIDATE_TASK_WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(
            "${{ steps.prose-base.outputs.base }}",
            yaml_value(yaml_step(workflow, "Check prose step"), "with", "base"),
        )
        self.assertEqual(
            "prose-base", yaml_value(yaml_step(workflow, "Resolve prose base step"), "id")
        )


class TestAPromotionCutFromTheDefaultBranchStandsDown(unittest.TestCase):
    """A conflicted promotion lands from a branch cut from the default branch that merges develop.

    Its head is not `develop`, so the name rule never reaches it. What it is read from is the
    head's content. Each line in a path the head changes is in that path at the head's merge base
    with develop or with the default branch. Both of those were reviewed. A name any branch can
    take decides nothing.
    """

    FACTS: ClassVar[dict[str, str]] = {
        "HEAD_REPOSITORY": "example/widget",
        "HEAD_REF": "promote/develop-to-main",
        "BASE_REF": "main",
    }

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.git("init", "-q", "-b", "main", str(self.root))
        self.write("ci.yml", "pin: 1\n")
        self.write("kept.txt", "kept\n")
        self.write("deps.txt", "alpha 1\nbeta\ngamma\ndelta\nomega 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "develop")
        self.write("ci.yml", "pin: 3\n# The pin moves with the hub.\n")
        self.write("deps.txt", "alpha 1\nbeta\ngamma\ndelta\n# Omega follows the hub.\nomega 2\n")
        self.git("commit", "-qam", "develop moves the pin")
        self.git("checkout", "-q", "main")
        self.write("ci.yml", "pin: 2\n")
        self.write("deps.txt", "alpha 2\nbeta\ngamma\ndelta\nomega 1\n")
        self.git("commit", "-qam", "main moves the pin")
        self.write("main-only.txt", "main only\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "main only")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.git("update-ref", "refs/remotes/origin/develop", "develop")
        self.git("checkout", "-qb", "promote/develop-to-main", "main")
        git_as_gate(self.root, "merge", "-q", "origin/develop", check=False)
        self.git("checkout", "--theirs", "ci.yml")
        self.git("add", "ci.yml")
        self.git("commit", "-qm", "take develop's side")

    def git(self, *args: str) -> str:
        return git_as_gate(self.root, *args)

    def write(self, name: str, text: str) -> None:
        (self.root / name).write_text(text, encoding="utf-8")

    def stand_down(self, model: str = "release", **facts: str) -> tuple[str, str, str]:
        head = {"HEAD_SHA": self.git("rev-parse", "HEAD")}
        return run_comment_stand_down_step(model, self.FACTS | head | facts, self.root)

    def test_the_documented_promotion_stands_down(self) -> None:
        code, output, log = self.stand_down()
        self.assertEqual(("0", "stand-down=true"), (code, output), log)
        self.assertIn("a promotion of develop into the default branch: true", log)

    def test_a_file_the_merge_combined_from_both_sides_stands_down(self) -> None:
        """Each side moved its own hunk, so the merged file matches neither side whole."""
        merged = self.git("show", "HEAD:deps.txt")
        for side in ("origin/main", "origin/develop"):
            self.assertNotEqual(self.git("show", f"{side}:deps.txt"), merged, side)
        code, output, log = self.stand_down()
        self.assertEqual(("0", "stand-down=true"), (code, output), log)

    def test_the_name_decides_nothing(self) -> None:
        code, output, log = self.stand_down(HEAD_REF="resolve/conflicted-release")
        self.assertEqual(("0", "stand-down=true"), (code, output), log)

    def test_a_line_the_promotion_adds_beyond_either_side_runs_the_rule(self) -> None:
        """A commit after the merge carries a line neither branch reviewed."""
        self.write("new.py", "# A comment no pull request reviewed.\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "an unreviewed line")
        code, output, log = self.stand_down()
        self.assertEqual(("0", "stand-down=false"), (code, output), log)
        self.assertIn("new.py holds a line that neither", log)

    def test_a_resolution_matching_neither_side_runs_the_rule(self) -> None:
        """A conflict resolved by hand is new content, however small."""
        self.write("ci.yml", "pin: 4\n")
        self.git("commit", "-qam", "a pin neither side holds")
        code, output, log = self.stand_down()
        self.assertEqual(("0", "stand-down=false"), (code, output), log)
        self.assertIn("ci.yml holds a line that neither", log)

    def test_a_feature_branch_cut_from_the_default_branch_runs_the_rule(self) -> None:
        self.git("checkout", "-qb", "feature/widget", "main")
        self.write("kept.txt", "changed\n")
        self.git("commit", "-qam", "a feature")
        code, output, log = self.stand_down(HEAD_REF="feature/widget")
        self.assertEqual(("0", "stand-down=false"), (code, output), log)

    def test_the_operational_model_runs_the_rule(self) -> None:
        code, output, log = self.stand_down("operational")
        self.assertEqual(("0", "stand-down=false"), (code, output), log)
        self.assertIn("a promotion of develop into the default branch: true", log)

    def test_a_fork_or_another_base_runs_the_rule(self) -> None:
        for facts in ({"HEAD_REPOSITORY": "fork/widget"}, {"BASE_REF": "next"}):
            with self.subTest(facts=facts):
                code, output, log = self.stand_down(**facts)
                self.assertEqual(("0", "stand-down=false"), (code, output), log)

    def test_an_unreadable_ancestry_runs_the_rule_rather_than_failing(self) -> None:
        """A missing develop ref or an unknown head is no promotion, and the step still passes."""
        code, output, log = self.stand_down(HEAD_SHA="f" * 40)
        self.assertEqual(("0", "stand-down=false"), (code, output), log)
        self.git("update-ref", "-d", "refs/remotes/origin/develop")
        code, output, log = self.stand_down()
        self.assertEqual(("0", "stand-down=false"), (code, output), log)


class TestDiffCommitChoosesTheBaseACommitAddsTo(unittest.TestCase):
    """`--diff-commit` diffs a merge against both parents, a commit against HEAD, a first commit whole.

    A hook passing `--diff HEAD` read every line a merged-in parent brought as added. So a comment
    another pull request landed failed a merge commit that adds none.
    """

    COMMENT = "# The value is read once, since the second read can disagree.\n"

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.git("init", "-q", "-b", "develop", str(self.root))

    def git(self, *args: str) -> None:
        git_as_gate(self.root, *args)

    def write(self, name: str, text: str) -> None:
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")

    def gate(
        self, *flags: str, check: str = "comment-added", glob: str = "*.py"
    ) -> tuple[int, str]:
        paths = sorted(str(p) for p in self.root.glob(glob))
        return run_gate(["--check", check, *flags, "--", *paths])

    def moved_doc(self) -> None:
        """`docs/a.md` links `gone.py`, which `docs/` holds and the top level once held."""
        self.write("docs/a.md", "See [it](gone.py).\n\n\n\nEnd.\n")
        self.write("docs/gone.py", "value = 1\n")
        self.write("gone.py", "value = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("rm", "-q", "gone.py")
        self.git("commit", "-qm", "delete the top-level copy")

    def test_a_merge_leaves_out_a_move_only_the_branch_made(self) -> None:
        """The branch's own move points the link at the deleted copy, which the merge adds nothing to."""
        self.moved_doc()
        self.git("checkout", "-qb", "feature")
        self.git("mv", "docs/a.md", "a.md")
        self.git("commit", "-qm", "feature moves the doc")
        self.git("checkout", "-q", "develop")
        self.write("docs/a.md", "See [it](gone.py).\n\n\n\nEnd, edited.\n")
        self.git("commit", "-qam", "develop edits the doc")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-commit", "develop")
        status, said = self.gate("--diff-commit", check="dead-path", glob="*.md")
        self.assertEqual(0, status, said)

    def test_a_merge_leaves_out_a_move_only_the_merged_in_parent_made(self) -> None:
        """Against HEAD the merged-in parent's move reads as one, and it is that parent's own."""
        self.moved_doc()
        self.git("checkout", "-qb", "feature")
        self.write("docs/a.md", "See [it](gone.py).\n\n\n\nEnd, feature.\n")
        self.git("commit", "-qam", "feature edits the doc")
        self.git("checkout", "-q", "develop")
        self.git("mv", "docs/a.md", "a.md")
        self.git("commit", "-qm", "develop moves the doc")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-commit", "develop")
        status, said = self.gate("--diff-commit", check="dead-path", glob="*.md")
        self.assertEqual(0, status, said)

    def test_a_merge_moving_a_parent_s_moved_file_reports_neither_parent_s_backlog(self) -> None:
        """Both diffs record a move to the new path, and a finding either source held is no one's new."""
        self.moved_doc()
        self.git("checkout", "-qb", "feature")
        self.write("tool.py", "value = 2\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "feature edits another file")
        self.git("checkout", "-q", "develop")
        self.git("mv", "docs/a.md", "a.md")
        self.git("commit", "-qm", "develop moves the doc, its link already dead there")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-commit", "develop")
        self.git("mv", "a.md", "c.md")
        status, said = self.gate("--diff-commit", check="dead-path", glob="*.md")
        self.assertEqual(0, status, said)

    def test_a_merge_reads_a_move_its_resolution_makes(self) -> None:
        """A file only the merged-in parent added, moved by the resolution, is the merge's own move.

        Against HEAD the new path is added rather than moved, so only the MERGE_HEAD diff records it.
        """
        self.moved_doc()
        self.git("checkout", "-qb", "feature")
        self.write("tool.py", "value = 2\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "feature edits another file")
        self.git("checkout", "-q", "develop")
        self.write("docs/b.md", "See [it](gone.py).\n\n\n\nEnd.\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "develop adds a doc")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-commit", "develop")
        self.git("mv", "docs/b.md", "b.md")
        status, said = self.gate("--diff-commit", check="dead-path", glob="*.md")
        self.assertEqual(1, status, said)
        self.assertIn("b.md:1: dead-path", said)

    def test_a_merge_reads_a_move_its_resolution_makes_of_a_branch_file(self) -> None:
        """A file only the branch added, moved by the resolution, is the merge's own move too.

        Against MERGE_HEAD the new path is added rather than moved, so only the HEAD diff records it.
        """
        self.moved_doc()
        self.git("checkout", "-qb", "feature")
        self.write("docs/b.md", "See [it](gone.py).\n\n\n\nEnd.\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "feature adds a doc")
        self.git("checkout", "-q", "develop")
        self.write("tool.py", "value = 2\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "develop edits another file")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-commit", "develop")
        self.git("mv", "docs/b.md", "b.md")
        status, said = self.gate("--diff-commit", check="dead-path", glob="*.md")
        self.assertEqual(1, status, said)
        self.assertIn("b.md:1: dead-path", said)

    def test_a_tree_git_cannot_read_is_refused_against_head(self) -> None:
        """No repository holds the file, so the refusal names the base a commit would use."""
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = outside
        self.write("tool.py", "value = 1\n")
        status, said = self.gate("--diff-commit")
        self.assertEqual(2, status, said)
        self.assertIn("cannot diff against 'HEAD'", said)

    def merge_in_progress(self) -> None:
        """Develop lands a comment, and feature merges it in without committing the merge."""
        self.write("tool.py", "value = 1\n")
        self.write("other.py", "other = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "feature")
        self.write("other.py", "other = 2\n")
        self.git("commit", "-qam", "feature side")
        self.git("checkout", "-q", "develop")
        self.write("tool.py", self.COMMENT + "value = 1\n")
        self.git("commit", "-qam", "develop side, comment landed by its own PR")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-commit", "develop")

    def test_a_merge_is_diffed_against_both_parents(self) -> None:
        self.merge_in_progress()
        status, said = self.gate("--diff-commit")
        self.assertEqual(0, status, said)
        self.assertIn("diff against 'MERGE_HEAD and HEAD'", said)

    def test_head_would_read_the_merged_in_comment_as_added(self) -> None:
        """The defect itself, so the case above is known to stand on a base that would bite."""
        self.merge_in_progress()
        status, said = self.gate("--diff", "HEAD")
        self.assertEqual(1, status, said)
        self.assertIn("tool.py:1: comment-added", said)

    def test_a_merge_leaves_out_a_comment_the_branch_already_committed(self) -> None:
        """Against MERGE_HEAD alone, a file both parents changed reads the branch's own lines as new."""
        self.write("tool.py", "value = 1\n")
        self.write("other.py", "other = 1\n\n\n\nend = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "feature")
        self.write("other.py", self.COMMENT + "other = 1\n\n\n\nend = 1\n")
        self.git("commit", "-qam", "feature comment, allowed where it landed")
        self.git("checkout", "-q", "develop")
        self.write("other.py", "other = 1\n\n\n\nend = 2\n")
        self.git("commit", "-qam", "develop edits the same file")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-ff", "--no-commit", "develop")
        status, said = self.gate("--diff-commit")
        self.assertEqual(0, status, said)

    def test_a_merge_still_refuses_a_comment_its_resolution_adds(self) -> None:
        self.merge_in_progress()
        self.write("other.py", self.COMMENT + "other = 3\n")
        status, said = self.gate("--diff-commit")
        self.assertEqual(1, status, said)
        self.assertIn("other.py:1: comment-added", said)
        self.assertNotIn("tool.py", said)

    def test_a_commit_that_is_no_merge_is_diffed_against_head(self) -> None:
        self.write("tool.py", self.COMMENT + "value = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.write("other.py", self.COMMENT + "other = 1\n")
        status, said = self.gate("--diff-commit")
        self.assertEqual(1, status, said)
        self.assertIn("diff against 'HEAD'", said)
        self.assertIn("other.py:1: comment-added", said)
        self.assertNotIn("tool.py", said)

    def test_a_first_commit_is_diffed_against_the_empty_tree(self) -> None:
        """No HEAD exists to diff against, and the empty tree reads everything staged as added."""
        self.write("tool.py", self.COMMENT + "value = 1\n")
        self.git("add", "-A")
        status, said = self.gate("--diff-commit")
        self.assertEqual(1, status, said)
        self.assertIn("diff against '4b825dc642cb6eb9a060e54bf8d69288fbee4904'", said)
        self.assertIn("tool.py:1: comment-added", said)

    def test_a_first_commit_in_a_sha256_repository_hashes_its_own_empty_tree(self) -> None:
        self.git("init", "-q", "--object-format=sha256", "-b", "develop", str(self.root / "wide"))
        self.root = self.root / "wide"
        self.write("tool.py", self.COMMENT + "value = 1\n")
        self.git("add", "-A")
        status, said = self.gate("--diff-commit")
        self.assertEqual(1, status, said)
        empty = "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"
        self.assertIn(f"diff against '{empty}'", said)

    def test_a_base_named_beside_it_is_refused(self) -> None:
        self.write("tool.py", "value = 1\n")
        status, said = self.gate("--diff-commit", "--diff", "HEAD")
        self.assertEqual(2, status, said)
        self.assertIn("--diff and --diff-commit each choose the base", said)


# Runs the gate as `__main__` with its first git call held open, so a signal lands mid-run.
INTERRUPT_LAUNCHER = """
import pathlib, runpy, subprocess, sys

READY = pathlib.Path(sys.argv[2])
start = subprocess.Popen

def held(cmd, *args, **kwargs):
    child = start([sys.executable, "-c", "import time; time.sleep(600)"], *args, **kwargs)
    READY.touch()
    return child

subprocess.Popen = held
sys.argv = [sys.argv[1], *sys.argv[3:]]
# A script run directly has its own directory first on the path, which run_path does not do.
sys.path.insert(0, str(pathlib.Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
class TestTheGateReRaisesAnInterrupt(unittest.TestCase):
    """A signal mid-run prints one line and ends the gate by the signal, with no traceback.

    The gate runs under this interpreter directly, since `uv run` would exit with a status rather
    than die by the signal. Its git call starts a stand-in child that sleeps past every wait here.
    The gate leads a process group of its own, so the harness can read whether that child outlived it.
    """

    def interrupted(
        self, sigs: tuple[signal.Signals, ...], dead_stderr: bool = False
    ) -> tuple[subprocess.Popen[str], str]:
        """Signal the gate once its git call blocks, returning the finished process and its stderr.

        With `dead_stderr`, the reader of its stderr closes just before the signal, as a Ctrl-C
        ends `tee` too. The interrupt line then meets a dead pipe, so the returned text is empty.
        """
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ready = outside / "started"
        launcher = outside / "launch.py"
        launcher.write_text(INTERRUPT_LAUNCHER, encoding="utf-8")
        (outside / "doc.md").write_text("A line.\n", encoding="utf-8")
        reader, writer = os.pipe() if dead_stderr else (-1, subprocess.PIPE)
        try:
            gate = subprocess.Popen(
                [sys.executable, str(launcher), str(PROSE_LINT_SCRIPT), str(ready)]
                + [str(outside / "doc.md")],
                stdout=subprocess.PIPE,
                stderr=writer,
                text=True,
                encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                start_new_session=True,
            )
        finally:
            if dead_stderr:
                os.close(writer)
        try:
            wait_until_started(gate, ready)
            if dead_stderr:
                os.close(reader)
                reader = -1
            for each in sigs:
                gate.send_signal(each)
            _, stderr = gate.communicate(timeout=60)
        finally:
            if reader != -1:
                os.close(reader)
            end_group(gate)
        assert_group_ended(gate.pid)
        return gate, stderr or ""

    @unittest.skipIf(
        signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
        "the gate keeps a SIGINT it inherits as ignored, as a background job's is",
    )
    def test_a_signal_mid_run_ends_the_gate_by_it(self) -> None:
        """A SIGTERM straight after a SIGINT is the one `uv run` forwards, and the SIGINT decides."""
        for sigs in ((signal.SIGINT,), (signal.SIGTERM,), (signal.SIGINT, signal.SIGTERM)):
            sig = sigs[0]
            with self.subTest(signals=[s.name for s in sigs]):
                gate, stderr = self.interrupted(sigs)
                self.assertEqual(-sig, gate.returncode, stderr)
                self.assertIn(f"prose_lint.py: interrupted by {sig.name}.", stderr)
                self.assertNotIn("Traceback", stderr)

    @unittest.skipIf(
        signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
        "the gate keeps a SIGINT it inherits as ignored, as a background job's is",
    )
    def test_a_dead_stderr_pipe_still_ends_the_gate_by_the_signal(self) -> None:
        """`prose_lint.py 2>&1 | tee` ends `tee` with the gate, so the interrupt line meets a dead pipe.

        The write was once unsuppressed, so it raised before the signal was re-sent and the gate
        exited 120 rather than dying by the signal.
        """
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                gate, _ = self.interrupted((sig,), dead_stderr=True)
                self.assertEqual(-sig, gate.returncode)

    def test_a_signal_handled_as_the_first_handler_starts_is_passed_over(self) -> None:
        """A SIGTERM handled as the SIGINT's handler starts leaves the SIGINT first.

        Python checks for signals as a function starts, so the pair above can be handled there.
        A profile hook makes that nested call at that point, so the order is fixed, not raced.
        """
        self.addCleanup(prose_lint.received.clear)
        prose_lint.received.clear()

        def nest(frame: FrameType, event: str, _arg: object) -> None:
            if event == "call" and frame.f_code is prose_lint.on_signal.__code__:
                sys.setprofile(None)
                prose_lint.on_signal(signal.SIGTERM, frame)

        sys.setprofile(nest)
        try:
            with self.assertRaises(KeyboardInterrupt):
                prose_lint.on_signal(signal.SIGINT, None)
        finally:
            sys.setprofile(None)
        self.assertEqual([signal.SIGINT], prose_lint.received)


class TestASignalAsGitStartsStillStopsIt(unittest.TestCase):
    """A signal landing while `Popen` starts git is held until the child is bound, so the stop reaches it.

    The stand-in `Popen` takes the signal once it has a child to return. Raised there, the signal
    would unwind with no child bound, and the git it started would run on. Each signal goes
    through the handler installed at that moment, so the stop's hold takes it there.
    """

    def setUp(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
            signal.signal(sig, prose_lint.on_signal)
        prose_lint.received.clear()
        self.addCleanup(prose_lint.received.clear)

    def run_child(self, child: FakeChild) -> None:
        with mock.patch.object(subprocess, "Popen", return_value=child):
            prose_lint.run_child(["git", "status"], None)

    def interrupted(self, call: Callable[[], object]) -> FakeChild:
        """Run `call` with a SIGTERM landing inside `Popen`, returning the child it was handed."""
        prose_lint.received.clear()
        child = FakeChild()

        def start(*_args: object, **_kwargs: object) -> FakeChild:
            deliver(signal.SIGTERM)
            return child

        with (
            mock.patch.object(subprocess, "Popen", side_effect=start),
            self.assertRaises(KeyboardInterrupt),
        ):
            call()
        return child

    def test_each_git_call_stops_its_child_and_then_raises(self) -> None:
        calls: dict[str, Callable[[], object]] = {
            "git_text": lambda: prose_lint.git_text("status"),
            "git_bytes": lambda: prose_lint.git_bytes(Path("."), "diff", "HEAD"),
        }
        for name, call in calls.items():
            with self.subTest(site=name):
                child = self.interrupted(call)
                self.assertEqual(["terminate", "timed-wait", "kill", "reap", "close"], child.calls)
                self.assertEqual([signal.SIGTERM], prose_lint.received)
                self.assertEqual([], prose_lint.held)

    def test_a_signal_held_by_a_failed_start_is_still_raised(self) -> None:
        """`git_text` reads a missing git as no answer, so the held signal must not go with it."""

        def start(*_args: object, **_kwargs: object) -> None:
            deliver(signal.SIGTERM)
            raise FileNotFoundError("git")

        with (
            mock.patch.object(subprocess, "Popen", side_effect=start),
            self.assertRaises(KeyboardInterrupt),
        ):
            prose_lint.git_text("status")
        self.assertEqual([signal.SIGTERM], prose_lint.received)
        self.assertEqual([], prose_lint.held)

    def test_a_first_signal_as_the_stop_wait_expires_still_kills_and_reaps_git(self) -> None:
        """Git outlasts SIGTERM after a failed read, and the first signal lands at the kill.

        Raised there, the signal would skip the kill, and git would run on after the script.
        Held, it replaces the failed read once git is reaped.
        """
        child = FakeChild(
            signal_at="kill-check", signum=signal.SIGTERM, communicate=OSError("read failed")
        )
        with self.assertRaises(KeyboardInterrupt) as caught:
            self.run_child(child)
        self.assertIsInstance(caught.exception.__context__, OSError)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGTERM], prose_lint.received)

    def test_a_git_outlasting_sigterm_is_killed_and_the_first_error_kept(self) -> None:
        """With no signal, the git still running after the stop's wait is killed and reaped.

        The wait's own timeout is suppressed, so the caller sees the error that started the stop.
        """
        original = OSError("read failed")
        child = FakeChild(communicate=original)
        with self.assertRaises(OSError) as caught:
            self.run_child(child)
        self.assertIs(original, caught.exception)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )

    def test_a_first_signal_as_the_first_stop_starts_leaves_the_second_call_to_stop(self) -> None:
        """Raised before the first stop's hold, the signal leaves the second call to stop git whole.

        Deleting that second call leaves git running, which this case fails on.
        """
        child = FakeChild(communicate=OSError("read failed"))
        with (
            signal_as_called(prose_lint.stop.__code__),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_child(child)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGTERM], prose_lint.received)

    def test_a_git_ending_in_the_stop_wait_is_not_killed(self) -> None:
        child = FakeChild(communicate=OSError("read failed"), ends_on_sigterm=True)
        with self.assertRaises(OSError):
            self.run_child(child)
        self.assertEqual(["communicate", "terminate", "timed-wait", "close"], child.calls)


class InterruptExitTests(InterruptExitCases, unittest.TestCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `run` installs its handler for both signals."""
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        prose_lint.received.clear()
        self.addCleanup(prose_lint.received.clear)
        self.module = prose_lint

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


VOCABULARY_CAP = 5
COLLECTIONS = (ast.Set, ast.List, ast.Tuple, ast.Dict)


def is_word(text: str) -> bool:
    """Whether `text` is letter runs joined by single spaces, hyphens, or apostrophes.

    So "had had" and "sentence-length" are words, while flags, paths with a separator, and
    environment variable names with an underscore are not.
    """
    return re.fullmatch(r"[A-Za-z]+(?:[ '-][A-Za-z]+)*", text) is not None


def split_words(node: ast.AST | None) -> int | None:
    """How many words a string literal split at runtime holds, or None where `node` is no such split."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "split"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
        and not node.keywords
    ):
        return None
    if not node.args:
        return sum(map(is_word, node.func.value.value.split()))
    sep = node.args[0]
    if (
        len(node.args) == 1
        and isinstance(sep, ast.Constant)
        and isinstance(sep.value, str)
        and sep.value
    ):
        return sum(map(is_word, node.func.value.value.split(sep.value)))
    return None


def words_in(node: ast.expr | None) -> int:
    """How many words a literal holds, nested literals included and a mapping's keys only beside one."""
    if (split := split_words(node)) is not None:
        return split
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return int(is_word(node.value))
    if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        return sum(words_in(element) for element in node.elts)
    if isinstance(node, ast.Dict):
        held = [words_in(value) for value in node.values]
        return sum(n + words_in(key) for key, n in zip(node.keys, held) if n)
    return 0


def data_entries(data: dict[str, dict[str, Any]]) -> set[str]:
    """The banned spellings and the exemption lists' entries, which the script may not spell itself.

    The stems and endings are fragments and the US forms are ordinary words, so neither is an
    entry. Neither are service accounts, since they are names like `root` an identifier can use.
    """
    entries = set(prose_lint.british_spellings(data["spelling"]))
    for name, values in data["exemptions"].items():
        if name != "service_accounts":
            entries.update(values)
    return entries


def vocabulary_in(source: str, data: dict[str, dict[str, Any]]) -> list[str]:
    """Where `source` holds spellings or exemptions that belong in `data`, the gate's data file.

    A literal of more than `VOCABULARY_CAP` words reads as a vocabulary rather than as logic. It is
    reported once, at the outermost literal that counts it.
    """
    entries = data_entries(data)
    nested: set[int] = set()
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and node.value in entries:
            found.append(f"{node.lineno}: {node.value!r} is a data file entry")
        if isinstance(node, ast.Dict):
            counted = [key for key, value in zip(node.keys, node.values) if words_in(value)]
            children: list[ast.expr | None] = [*counted, *node.values]
        elif isinstance(node, (ast.Set, ast.List, ast.Tuple)):
            children = list(node.elts)
        elif isinstance(node, ast.Call) and split_words(node) is not None:
            children = []
        else:
            continue
        nested.update(
            id(child)
            for child in children
            if isinstance(child, COLLECTIONS) or split_words(child) is not None
        )
        words = words_in(node)
        if id(node) not in nested and words > VOCABULARY_CAP:
            found.append(f"{node.lineno}: a literal of {words} words")
    return found


class TestVocabularyLivesInTheData(unittest.TestCase):
    """Vocabulary and exemptions live in the data file, so the script holding them is a defect."""

    DATA: ClassVar[dict[str, dict[str, Any]]] = {
        "spelling": {
            "odd": {"whilst": "while"},
            "ise_stems": ["real"],
            "ise_endings": [["ise", "ize"]],
            "our_stems": [],
            "our_endings": [],
            "re_stems": [],
            "re_endings": [],
        },
        "exemptions": {
            "dupword_allow": ["had had"],
            "hub_hosted": ["OPERATIONS.md"],
            "service_accounts": ["root"],
        },
    }

    def test_the_gate_holds_none(self) -> None:
        data: dict[str, Any] = json.loads(
            (PROSE_LINT_SCRIPT.parent / "prose-gate.json").read_text(encoding="utf-8")
        )
        self.assertEqual([], vocabulary_in(PROSE_LINT_SCRIPT.read_text(encoding="utf-8"), data))

    def test_a_word_list_past_the_cap_is_vocabulary(self) -> None:
        words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]
        found = vocabulary_in(f"WORDS = frozenset({set(words)!r})\n", self.DATA)
        self.assertEqual(["1: a literal of 6 words"], found)
        self.assertEqual([], vocabulary_in(f"WORDS = {words[:VOCABULARY_CAP]!r}\n", self.DATA))

    def test_a_word_list_split_at_runtime_is_vocabulary(self) -> None:
        for source in (
            'WORDS = "alpha bravo charlie delta echo foxtrot".split()\n',
            'WORDS = "alpha,bravo,charlie,delta,echo,foxtrot".split(",")\n',
            'WORDS = ["alpha bravo charlie delta echo foxtrot".split()]\n',
        ):
            with self.subTest(source=source):
                self.assertEqual(["1: a literal of 6 words"], vocabulary_in(source, self.DATA))
        self.assertEqual([], vocabulary_in('WORDS = "alpha bravo charlie".split()\n', self.DATA))

    def test_a_word_mapping_counts_both_sides(self) -> None:
        found = vocabulary_in('WORDS = {"aa": "bb", "cc": "dd", "ee": "ff"}\n', self.DATA)
        self.assertEqual(["1: a literal of 6 words"], found)

    def test_nested_word_lists_count_once_at_the_outermost(self) -> None:
        for source, words in (
            ('PAIRS = (("grey", "gray"), ("kerb", "curb"), ("tyre", "tire"))\n', 6),
            ('GROUPS = {"a": ["w", "x", "y"], "b": ["z", "v", "u"]}\n', 8),
            ('INNER = [["a", "b", "c", "d", "e", "f"]]\n', 6),
            ('KEYED = {("aa", "bb", "cc", "dd", "ee", "ff"): len}\n', 6),
            ('COUNTED = {("aa", "bb", "cc", "dd", "ee", "ff"): ["x"]}\n', 7),
        ):
            with self.subTest(source=source):
                found = vocabulary_in(source, self.DATA)
                self.assertEqual([f"1: a literal of {words} words"], found)

    def test_a_dispatch_table_and_punctuation_are_logic(self) -> None:
        rules = ("charset", "dash", "dupword", "semicolon", "spelling", "sentence-length")
        names = ", ".join(f'"{rule}": (len, frozenset({{"prose", "comment"}}))' for rule in rules)
        source = f"TABLE = {{{names}}}\nMARKS = ('.', '!', '?', ':', ';', ',', '|')\n"
        self.assertEqual([], vocabulary_in(source, self.DATA))

    def test_flags_paths_and_underscored_names_are_not_words(self) -> None:
        source = (
            'ARGS = ("--unified=0", "--no-color", "--no-ext-diff", "-z", "--name-only", "--cached")\n'
            'PATHS = ("docs/notes", "src/app", "repo-config/labels", "a/b", "x/y", "lib/core")\n'
            'WINDOWS = ("docs\\\\notes", "src\\\\app", "a\\\\b", "x\\\\y", "lib\\\\core", "c\\\\d")\n'
            'GIT = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", '
            '"GIT_NAMESPACE", "GIT_COMMON_DIR"})\n'
        )
        self.assertEqual([], vocabulary_in(source, self.DATA))

    def test_a_data_file_entry_copied_into_the_script(self) -> None:
        for entry in ("whilst", "realise", "had had", "OPERATIONS.md"):
            with self.subTest(entry=entry):
                found = vocabulary_in(f"if word == {entry!r}:\n    pass\n", self.DATA)
                self.assertEqual([f"1: {entry!r} is a data file entry"], found)

    def test_fragments_us_forms_and_field_names_are_not_entries(self) -> None:
        for literal in ("while", "real", "ise", "root", "odd", "ise_stems"):
            with self.subTest(literal=literal):
                self.assertEqual(
                    [], vocabulary_in(f"if word == {literal!r}:\n    pass\n", self.DATA)
                )


class TestHarness(unittest.TestCase):
    def test_this_module_collects_a_plausible_number_of_cases(self) -> None:
        """A module whose cases fail to load still reports OK, which is a pass proving nothing."""
        loaded = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
        self.assertGreaterEqual(loaded.countTestCases(), 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
