#!/usr/bin/env python3
"""Stop guard: send a turn back when its closing message asks the maintainer something in prose.

Registered as a Claude Code Stop hook. It reads the turn's closing message from the JSON on stdin,
and prints a block decision when that message holds one of these:

- a question: the last paragraph ends in a question mark, or a question anywhere in the message
  addresses the reader, such as "Should I" or "Do you want".
- an offer: a sentence such as "Tell me if you want" or "Say the word".
- an input-line command: a fenced block holding a `!` line that does not open the message.
- a terminal command: a shell or untagged fenced block whose lead-in line says to run or paste it.

`GOVERNANCE.md` "Communicating with the User" states the rule behind each. It requires one shape of
message that holds a command, a `!` block opening the message. Any question in that message follows
the block as a numbered list, so a message of that shape passes whole.

Code, quoted text, block quotes, and table rows are never read for a question or an offer. What
this misses is an ask written as a statement, such as "the merge needs your go-ahead", since a report
uses the same words.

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
RUN_LEAD = re.compile(r"\b(?:run|paste|execute)\b", re.IGNORECASE)
SET_ASIDE = re.compile(r"`[^`]*`|\"[^\"]*\"|\u201c[^\u201d]*\u201d")
CLOSERS = "\"')]*_\u201d"
SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]*_\u201d]*\s+")
ADDRESSED = re.compile(
    r"\b(?:(?:do|would|will|can|could|are|did|have|is|should) you"
    r"|(?:want|like) me to"
    r"|(?:should|shall|may|can|could) I"
    r"|you (?:want|prefer|like)"
    r"|approve"
    r"|OK to)\b",
    re.IGNORECASE,
)
OFFER = re.compile(
    r"\b(?:(?:let me know|tell me) (?:if|whether|which) (?:you\b|I should\b|to\b)"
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
    "for each option. Background work still running is no reason to ask in prose, and neither is a "
    "reminder on how to word an approval question in a message."
)
INPUT_TEXT = (
    "Send the message again opening on the fenced block that holds the `!` line, with several "
    "commands joined by `&&`. Put any question after it as a numbered list, then the report. Open "
    "no prompt in that turn, since a prompt covers the input line the command is typed at."
)
TERMINAL_TEXT = (
    "Put the exact command in the text of an AskUserQuestion question, complete and ready to "
    "paste. Where this session's input line can run it, send it as a fenced `!` line opening the "
    "message instead. Where you can run it yourself, run it. Where the maintainer asked for the "
    "command and it is the answer, end the turn again as it was."
)
UNATTENDED_TEXT = (
    "Where the maintainer started this run to go on without them, ask nothing. Record what is owed "
    "where the run's own rules say, and end the turn without the question."
)


class Block(NamedTuple):
    """One fenced block: its info string, its first line with text, the prose line before it, and whether it opens the message."""

    info: str
    first: str
    lead: str
    opens: bool


def read_message(text: str) -> tuple[list[str], list[Block]]:
    """The message's prose lines and its fenced blocks. A block, a block quote, and a table row each leave a blank line."""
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
            prose.append("")
            continue
        if line.strip():
            lead = line
        prose.append(
            "" if line.lstrip().startswith((">", "|")) else SET_ASIDE.sub("CODE", line).strip()
        )
    if fence:
        blocks.append(Block(info, first, lead, opens))
    return prose, blocks


def asks(prose: list[str]) -> bool:
    """Whether the last paragraph ends on a question, or any question addresses the reader."""
    last = next((line for line in reversed(prose) if line), "")
    if last.rstrip(CLOSERS).endswith("?"):
        return True
    return any(
        sentence.rstrip(CLOSERS).endswith("?") and ADDRESSED.search(sentence)
        for line in prose
        if "?" in line
        for sentence in SENTENCE_END.split(line)
    )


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
    if any(INPUT_LINE.match(b.first) for b in shell):
        found.append(INPUT_COMMAND)
    if any(RUN_LEAD.search(b.lead) and not INPUT_LINE.match(b.first) for b in shell):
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
    if INPUT_COMMAND in found:
        # A prompt opened beside a `!` line covers the input line, so the ask text would contradict this one.
        parts.append(INPUT_TEXT)
    else:
        if QUESTION in found or OFFERED in found:
            parts.append(ASK_TEXT)
        if TERMINAL_COMMAND in found:
            parts.append(TERMINAL_TEXT)
    parts.append(UNATTENDED_TEXT)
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
        data: object = json.load(sys.stdin)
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
