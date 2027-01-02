#!/usr/bin/env python3
"""Stop guard: send a turn back when its closing message asks the maintainer something in prose.

Registered as a Claude Code Stop hook. It reads the turn's closing message from the JSON on stdin,
and prints a block decision when that message holds one of these:

- a question: one that ends the message, or one followed by its options or a recommendation. One
  that addresses the reader counts anywhere, such as "Should I" or "Do you want".
- an offer: a sentence such as "Tell me if you want" or "Say the word".
- an input-line command: a `!` command, in a fenced block or inline, in a message that does not open
  on one. An inline one counts where it ends its line or the message says to run, type, or paste it.
- a terminal command: a shell or untagged fenced block whose lead-in line says to run or paste it.
  An inline command counts where the message says to run it in a terminal or with `sudo`.

`GOVERNANCE.md` "Communicating with the User" states the rule behind each. It requires one shape of
message that holds a command, a `!` block opening the message. Any question in that message follows
the block as a numbered list, so a message of that shape passes whole.

Code, quoted text, block quotes, and table rows are never read for a question or an offer. Each
shape is matched by pattern, so a wording the patterns do not hold passes. This misses an ask
written as a statement, such as "the merge needs your go-ahead", since a report uses the same words.
It also misses an inline command that says nothing on where to run it. A report describes what a
tool runs in the same way.

It blocks once per turn, so a wrong match costs one more step and never a loop. Claude Code sets
`stop_hook_active` on the stop that follows a block, and that stop passes. It leaves a seat with no
maintainer alone. A subagent ends on SubagentStop, where this is not registered, and an input
carrying an `agent_id` passes. A non-interactive run, such as `claude -p`, passes on the
`CLAUDE_CODE_SESSION_ATTENDED=0` Claude Code sets there. That variable is observed rather than
documented, so a run without it is read as attended. An interactive session its maintainer has
walked away from looks attended too, so the block text says what such a run does instead.

Markdown is read by line here rather than with a parser, since a hook stays standard-library only
and the standard library has none.

Run `prose-ask-guard.py --selftest` for a short check without Claude Code.
"""

import json
import os
import re
import sys
from collections.abc import Mapping
from typing import NamedTuple

ATTENDED_ENV = "CLAUDE_CODE_SESSION_ATTENDED"

FENCE = re.compile(r"\s*(`{3,}|~{3,})(.*)")
SHELL_INFO = re.compile(r"(?:sh|bash|shell|console|zsh|powershell|pwsh|ps1)?", re.IGNORECASE)
INPUT_LINE = re.compile(r"\s*!\s*[\w./~$\"'({]")
# Outside a shell block, `!name` is as likely an ignore rule as a command, so the space decides.
SPACED_INPUT_LINE = re.compile(r"\s*!\s+[\w./~$\"'({]")
PLAIN_INFO = re.compile(r"(?:text|txt)?", re.IGNORECASE)
# What puts a verb in the imperative, so "the CI run failed" and "the job will now run" are not read as instructions.
TOLD = (
    r"(?:^\s*(?:[-*+]\s+|\d+[.)]\s+)?|[.:;,!?)*\u2014]\s*|\bplease\s+|\band\s+"
    r"|\byou(?:'ll| will)?\s+(?:can|must|should|may|need to|have to)\s+)"
    r"(?:(?:to|then|now|just|please|also)\s+)*"
)
PLACE = r"\b(?:terminal|yourself|your (?:host|machine|clone|checkout))\b"
RUN_LEAD = re.compile(TOLD + r"(?:run|paste|execute)\b|\byour (?:own )?terminal\b", re.IGNORECASE)
INLINE_RUN = re.compile(
    TOLD + rf"(?:run|paste|execute) (?:SUDO\b|CODE\b.*{PLACE})"
    rf"|{PLACE}[^.?!]*,\s*(?:then )?(?:run|paste|execute) CODE\b",
    re.IGNORECASE,
)
INLINE_INPUT = re.compile(
    r"\bBANG[.*]*$|" + TOLD + r"(?:run|type|enter|paste) (?:BANG|NEGATED)\b", re.IGNORECASE
)
SET_ASIDE = re.compile(r"`[^`]*`|\"[^\"]*\"|\u201c[^\u201d]*\u201d")
LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")
RECOMMENDS = re.compile(r"\brecommend", re.IGNORECASE)
CLOSERS = "\"')]*_\u201d"
SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]*_\u201d]*\s+")
ADDRESSED = re.compile(
    r"\b(?:(?:do|would|will|can|could|are|did|have|is|should) you"
    r"|(?:want|like) me to"
    r"|(?:should|shall|may|can|could) I"
    r"|you (?:want|prefer|like)"
    r"|(?:I|you) approve"
    r"|OK to)\b",
    re.IGNORECASE,
)
OFFER = re.compile(
    r"\b(?:(?:let me know|tell me) (?:if|whether|which)"
    r" (?:I should\b|to\b|you(?:'d| would| want| prefer| like| agree| approve| need)\b)"
    r"|(?:let me know|tell me) (?:how|what|which)(?: \w+){0,3} you(?:'d| would| want| prefer| like)\b"
    r"|say the word\b"
    r"|if you(?:'d| would) like(?: me to\b|,? I can\b|,? I'll\b)"
    r"|if you want(?: me to\b|,? I can\b|,? I'll\b))",
    re.IGNORECASE,
)

QUESTION = "a question"
OFFERED = "an offer that needs an answer"
INPUT_COMMAND = "a `!` command that does not open the message"
TERMINAL_COMMAND = "a command for the maintainer to run outside this session"

ASK_TEXT = (
    "Put it through the AskUserQuestion tool now, loading that tool first where it is deferred. "
    "Make each question read whole on its own, with the recommended option first and the reason "
    "for each option."
)
INPUT_TEXT = (
    "Send the message again opening on a fenced block that holds the `!` line, with several "
    "commands joined by `&&`. After it, put each question and each command for another terminal as "
    "a numbered list, then the report. Ask for a reply once the command has run. Open no prompt in "
    "that turn, since a prompt covers the input line the command is typed at."
)
TERMINAL_TEXT = (
    "Where the command is yours to run, run it. A step the rules keep with the maintainer, such as "
    "a merge, a release, or a delete, stays theirs whatever your credentials allow. A command that "
    "stays theirs goes one of two ways. Where this session's input line can run it, send the "
    "message again opening on a fenced block that holds it as a `!` line, with each question after "
    "it as a numbered list and no prompt open. Where it cannot, as with a typed password or another "
    "host, put the exact command in the text of an AskUserQuestion question, and ask any other "
    "question in that prompt too."
)
BACKGROUND_TEXT = (
    "Background work still running is no reason to ask in prose, and neither is a reminder on how "
    "to word an approval question in a message."
)
EXIT_TEXT = (
    "Two cases ask nothing. Where the message needs nothing from the maintainer, such as a question "
    "it answers itself or a command they asked to be told, end the turn again as it was. Where the "
    "maintainer started this run to go on without them, record what is owed where the run's own "
    "rules say, and end the turn without the question."
)


class Block(NamedTuple):
    """One fenced block: its info string, its first line with text, the prose line before it, and whether it opens the message."""

    info: str
    first: str
    lead: str
    opens: bool


def placeholder(span: re.Match[str]) -> str:
    """The word standing in for an inline code span or quoted text, which keeps only what kind of command it was."""
    text = span[0].strip("`").strip()
    if span[0][0] != "`":
        return "QUOTE"
    if re.match(r"!\s+[\w./~]", text):
        return "BANG"
    if re.match(r"![\w./~]", text):
        return "NEGATED"
    return "SUDO" if text.startswith("sudo ") else "CODE"


def read_message(text: str) -> tuple[list[str], list[Block]]:
    """The message's prose lines and its fenced blocks. A block, a block quote, and a table row each leave `CODE` in place."""
    prose: list[str] = []
    blocks: list[Block] = []
    lead = ""
    fence = info = first = ""
    opens = False
    for line in text.splitlines():
        marker = FENCE.match(line)
        if fence:
            if (
                marker
                and marker[1][0] == fence[0]
                and len(marker[1]) >= len(fence)
                and not marker[2].strip()
            ):
                blocks.append(Block(info, first, lead, opens))
                fence = ""
            elif not first:
                first = line.strip()
            continue
        if marker and not (marker[1][0] == "`" and "`" in marker[2]):
            fence, info, first = marker[1], marker[2].strip(), ""
            opens = not lead and not blocks
            prose.append("CODE")
            continue
        if line.strip():
            lead = line
        prose.append(
            "CODE"
            if line.lstrip().startswith((">", "|"))
            else SET_ASIDE.sub(placeholder, line).rstrip()
        )
    if fence:
        blocks.append(Block(info, first, lead, opens))
    return prose, blocks


def opens_list(line: str, after: str) -> bool:
    """Whether `after` starts a list under `line`, rather than being the next item of the list `line` is in."""
    if not LIST_ITEM.match(after):
        return False
    return not LIST_ITEM.match(line) or indent(after) > indent(line)


def indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def asks(prose: list[str]) -> bool:
    """Whether a question ends the message, comes with its options or a recommendation, or addresses the reader."""
    lines = [line for line in prose if line]
    for number, line in enumerate(lines):
        if "?" not in line:
            continue
        after = lines[number + 1] if number + 1 < len(lines) else None
        if line.rstrip(CLOSERS).endswith("?") and (after is None or opens_list(line, after)):
            return True
        questions = [s for s in SENTENCE_END.split(line) if s.rstrip(CLOSERS).endswith("?")]
        if questions and RECOMMENDS.search(f"{line} {after or ''}"):
            return True
        if any(ADDRESSED.search(question) for question in questions):
            return True
    return False


def findings(text: str) -> list[str]:
    """What the message puts to the maintainer outside the prompt, in the order the block text names it."""
    prose, blocks = read_message(text)
    if blocks and blocks[0].opens and INPUT_LINE.match(blocks[0].first):
        return []
    found = []
    if asks(prose):
        found.append(QUESTION)
    if any(OFFER.search(line.replace("\u2019", "'")) for line in prose):
        found.append(OFFERED)
    shell = [b for b in blocks if SHELL_INFO.fullmatch(b.info)]
    typed = [
        b
        for b in blocks
        if (PLAIN_INFO.fullmatch(b.info) and SPACED_INPUT_LINE.match(b.first))
        or (b.info and SHELL_INFO.fullmatch(b.info) and INPUT_LINE.match(b.first))
    ]
    if typed or any(INLINE_INPUT.search(line) for line in prose):
        found.append(INPUT_COMMAND)
    if any(RUN_LEAD.search(b.lead) and b not in typed for b in shell) or any(
        INLINE_RUN.search(line) for line in prose
    ):
        found.append(TERMINAL_COMMAND)
    return found


def block_reason(found: list[str]) -> str:
    """The text Claude reads on a block: what was found, and the one way to send each again."""
    opening = (
        f"This turn's closing message holds {' and '.join(found)}, and the maintainer does not see "
        "an ask left in prose. The fleet rule is `GOVERNANCE.md` "
        '"Communicating with the User".'
    )
    parts = [opening]
    # One instruction only, since a prompt opened beside a `!` line covers the input line it is typed at.
    if INPUT_COMMAND in found:
        parts.append(INPUT_TEXT)
    elif TERMINAL_COMMAND in found:
        parts.append(TERMINAL_TEXT)
    else:
        parts.append(ASK_TEXT)
    parts += [BACKGROUND_TEXT, EXIT_TEXT]
    return " ".join(parts)


def classify(data: Mapping[str, object], environ: Mapping[str, str]) -> str:
    """The block reason for one Stop input, or an empty string where the turn may end."""
    if data.get("stop_hook_active") or data.get("agent_id") or environ.get(ATTENDED_ENV) == "0":
        return ""
    text = data.get("last_assistant_message")
    found = findings(text) if isinstance(text, str) else []
    return block_reason(found) if found else ""


def _selftest() -> int:
    cases: list[tuple[str, dict[str, object], dict[str, str], bool]] = [
        ("The checks pass.\n\nShould I merge it?", {}, {}, True),
        ("The checks pass and the branch is pushed.", {}, {}, False),
        ("Tell me if you want it filed.", {}, {}, True),
        ("Done.\n\n```\n! make clean\n```", {}, {}, True),
        ("```\n! make clean\n```\n\n1. Should I merge it?", {}, {}, False),
        ("Run this in a terminal:\n\n```sh\nsudo make install\n```", {}, {}, True),
        ("Should I merge it?", {"stop_hook_active": True}, {}, False),
        ("Should I merge it?", {"agent_id": "a1"}, {}, False),
        ("Should I merge it?", {}, {ATTENDED_ENV: "0"}, False),
    ]
    ok = True
    for text, extra, environ, want in cases:
        got = bool(classify({"last_assistant_message": text, **extra}, environ))
        ok = ok and got == want
        print(f"  {'ok  ' if got == want else 'FAIL'} block={got!s:5} want={want!s:5} {text!r}")
    print("SELFTEST PASS" if ok else "SELFTEST FAIL")
    return 0 if ok else 1


def _main() -> None:
    try:
        # Bytes, since Claude Code writes UTF-8 and Python reads a Windows pipe as text in the ANSI code page.
        data: object = json.loads(sys.stdin.buffer.read())
    except ValueError:
        sys.exit(0)
    # A hook that cannot read its input lets the turn end, since a turn that cannot end is the worse failure.
    reason = classify(data, os.environ) if isinstance(data, dict) else ""
    if reason:
        print(json.dumps({"decision": "block", "reason": reason}))
    sys.exit(0)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    _main()
