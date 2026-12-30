"""The words of a review thread's opening comment, without the markup a reviewer wraps them in.

This is a library module and has no command line, and nothing here makes a call. The digest's thread
line and `pr_review_rounds.describe` both cut `thread_words` to their own width.
`pr_review_rounds.matching_threads` compares `--match` against it beside the raw comment.

A reviewer opens a comment on a marker, an icon, a severity line, or a collapsed log, none of which
says what it found. A comment with none of those reads as its own text on one line.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.html_inline import html_inline
from markdown_it.rules_inline.image import image
from markdown_it.token import Token
from pr_review_copilot import first_comment
from pr_review_payload import Node

# The tags GitHub renders.
# Any other, such as a `<path>` placeholder, is the writer's own word.
JOINED = "a|b|code|del|em|i|img|ins|kbd|picture|s|small|source|span|strong|sub|sup|u"
SPACED = (
    "blockquote|br|dd|details|div|dl|dt|h[1-6]|hr|li|ol|p|pre|summary|table|tbody|td|th|thead|tr|ul"
)
MARKUP = re.compile(rf"<!--|</?(?:{JOINED}|(?P<spaced>{SPACED}))(?![\w-])", re.IGNORECASE)
FOLD = re.compile(r"<(?P<end>/?)details(?![\w-])", re.IGNORECASE)

# The labels CodeRabbit writes on its severity line.
# A line holding any other word is kept.
LABELS = frozenset(
    (
        *("critical", "major", "minor", "trivial", "info"),
        *("potential issue", "nitpick", "refactor suggestion"),
        *("functional correctness", "data integrity & integration", "stability & availability"),
        *("security & privacy", "maintainability & code quality", "performance & scalability"),
        *("quick win", "heavy lift", "low value"),
    )
)
LABEL_EDGE = re.compile(r"^[\W_]+|[\W_]+$")


def spanned(rule: Callable[[StateInline, bool], bool]) -> Callable[[StateInline, bool], bool]:
    """`rule`, recording on the token it adds where that token's source starts and ends."""

    def run(state: StateInline, silent: bool) -> bool:
        at = state.pos
        found = rule(state, silent)
        if found and not silent:
            state.tokens[-1].meta.update(at=at, end=state.pos)
        return found

    return run


# Only what tells markup from code, so a list marker or a heading stays in the text as written.
PARSER = MarkdownIt("zero", {"html": True}).enable(
    [
        "code",
        "fence",
        "html_block",
        "autolink",
        "backticks",
        "escape",
        "html_inline",
        "image",
        "link",
    ]
)
PARSER.inline.ruler.at("html_inline", spanned(html_inline))
PARSER.inline.ruler.at("image", spanned(image))


def is_labels(block: str) -> bool:
    """Whether a block is a severity line, meaning two or more known labels and nothing else."""
    parts = re.split(r"[|\u00b7]", block)
    return len(parts) > 1 and all(LABEL_EDGE.sub("", p).lower() in LABELS for p in parts)


def has_words(text: str) -> bool:
    """Whether the text holds a letter or a digit."""
    return any(map(str.isalnum, text))


def split_block(inline: Token, depth: int) -> tuple[str, str, int]:
    """One block's text outside and inside a collapsed section, and the section depth after it."""
    parts, at = ["", ""], 0
    for child in inline.children or []:
        tag = MARKUP.match(child.content) if child.type == "html_inline" else None
        if tag is None and child.type != "image":
            continue
        gap = " " if tag and tag["spaced"] else ""
        parts[depth > 0] += inline.content[at : child.meta["at"]] + gap
        at = child.meta["end"]
        if tag and (fold := FOLD.match(child.content)):
            depth = max(0, depth - 1) if fold["end"] else depth + 1
    parts[depth > 0] += inline.content[at:]
    return parts[0], parts[1], depth


def read_words(body: str) -> str:
    """`finding_words` before its fallback, so a body the parser trips on raises here."""
    source = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    shown, folded, depth = [], [], 0
    for token in PARSER.parse(source):
        if token.type in ("fence", "code_block") and token.map:
            outside, inside = "\n".join(lines[slice(*token.map)]), ""
            if depth:
                outside, inside = inside, outside
        elif token.type in ("inline", "html_block"):
            inline = token if token.type == "inline" else PARSER.parseInline(token.content)[0]
            outside, inside, depth = split_block(inline, depth)
        else:
            continue
        shown.append(outside)
        folded.append(inside)
    first = next((n for n, block in enumerate(shown) if has_words(block)), None)
    if first is not None and is_labels(shown[first]):
        rest = [*shown[:first], *shown[first + 1 :]]
        shown = rest if has_words("".join([*rest, *folded])) else shown
    return " ".join("\n".join([*shown, *folded]).split())


def finding_words(body: str) -> str:
    """A comment's words on one line, opening on the finding rather than on its markup.

    HTML comments, the tags GitHub renders, and images are left out, except in code. So is a
    leading severity line where other words follow. A collapsed section's text moves behind the
    rest. A comment of markup alone, or one this trips on, reads as its raw text.
    """
    try:
        words = read_words(body)
    except Exception:  # noqa: BLE001 - A gate prints this line, so no body may stop it.
        words = ""
    return words if has_words(words) else " ".join(body.split())


def thread_words(thread: Node) -> str:
    """`finding_words` of a thread's opening comment."""
    return finding_words(first_comment(thread).get("body") or "")
