"""The words of a review thread's opening comment, without the markup a reviewer wraps them in.

This is a library module and has no command line, and nothing here makes a call. The digest's thread
line and `pr_review_rounds.describe` both cut `thread_words` to their own width.
`pr_review_rounds.matching_threads` compares `--match` against it beside the raw comment.

A reviewer opens a comment on a marker, an icon, a severity line, or a collapsed log, none of which
says what it found. The severity line's labels are `severity_line` in `reviewers/<name>.json`. A
comment with none of those reads as its own text on one line.
"""

from __future__ import annotations

import re

import pr_review_copilot as adapter
from markdown_it import MarkdownIt
from markdown_it.rules_inline.html_inline import html_inline
from markdown_it.rules_inline.image import image
from markdown_it.token import Token
from pr_review_payload import Node

# The tags left out, which only style a word, lay text out, or show an icon.
# Any other stays, being a placeholder such as `<path>` or one whose loss changes what the words say.
# So `sup`, `sub`, `del`, `s`, `strike`, and `ins` stay.
JOINED = "a|b|code|em|i|img|kbd|picture|small|source|span|strong|u"
SPACED = (
    "blockquote|br|dd|details|div|dl|dt|h[1-6]|hr|li|ol|p|pre|summary|table|tbody|td|th|thead|tr|ul"
)
MARKUP = re.compile(rf"<!--|</?(?:{JOINED}|(?P<spaced>{SPACED}))(?![\w-])", re.IGNORECASE)

# The nesting past which a body reads raw, under the depth at which the parser drops text.
DEEPEST = 15
# Only what tells markup from code, so a heading or a quote mark stays in the text as written.
BLOCKS = ["code", "fence", "html_block", "list"]
SPANS = ["autolink", "backticks", "escape", "html_inline", "image", "link"]
PARSER: MarkdownIt = MarkdownIt("zero", {"html": True}).enable([*BLOCKS, *SPANS])
PARSER.inline.ruler.at("html_inline", adapter.spanned(html_inline))
PARSER.inline.ruler.at("image", adapter.spanned(image))


def is_severity_line(block: str, login: str) -> bool:
    """Whether a block is two or more of this reviewer's severity labels and no other word.

    `label` drops non-ASCII text and any tag before the match. So a block still holding a non-ASCII
    letter or digit, or a tag such as a `<path>` placeholder, is not a severity line. A character
    U+FE0F follows is an emoji, not a letter.
    """
    unemojied = re.sub(".\ufe0f", "", block)
    unmatched = has_words("".join(c for c in unemojied if not c.isascii()))
    if login not in adapter.LOGINS or "<" in block or unmatched:
        return False
    known = adapter.VOCABULARIES[adapter.LOGINS[login]]["severity_line"]
    parts = re.split(r"[|\u00b7]", block)
    return len(parts) > 1 and all(adapter.matched(known, adapter.label(p)) for p in parts)


def has_words(text: str) -> bool:
    """Whether the text holds a letter or a digit."""
    return any(map(str.isalnum, text))


def as_written(token: Token, lines: list[str]) -> str:
    """The source of a list marker or a code block, and nothing for a token holding no text."""
    text: str = token.content
    if token.type == "list_item_open":
        text = token.info + token.markup
    elif token.type == "fence" and token.map:
        raw = "\n".join(lines[slice(*token.map)])
        text = raw[raw.index(token.markup) :]
    return text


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
        fold = adapter.TAG.match(child.content) if tag else None
        if fold and fold[2].lower() == "details":
            depth = max(0, depth - 1) if fold[1] else depth + 1
    parts[depth > 0] += inline.content[at:]
    return parts[0], parts[1], depth


def read_words(body: str, login: str) -> str:
    """`finding_words` before its fallback, so a body the parser trips on raises here."""
    source = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    shown, folded, depth = [], [], 0
    token: Token
    for token in PARSER.parse(source):
        if token.level > DEEPEST:
            raise ValueError("nested deeper than the parser reads whole")
        if token.type in ("inline", "html_block"):
            inline: Token = (
                token if token.type == "inline" else PARSER.parseInline(token.content)[0]
            )
            outside, inside, depth = split_block(inline, depth)
            shown.append(outside)
            folded.append(inside)
        else:
            (folded if depth else shown).append(as_written(token, lines))
    first = next((n for n, block in enumerate(shown) if has_words(block)), None)
    if first is not None and is_severity_line(shown[first], login):
        rest = [*shown[:first], *shown[first + 1 :]]
        shown = rest if has_words("".join([*rest, *folded])) else shown
    return " ".join("\n".join([*shown, *folded]).split())


def finding_words(body: str, login: str) -> str:
    """The words of a comment `login` wrote, on one line, opening on the finding.

    HTML comments, images, and the tags `MARKUP` names are left out, except in code. The parser
    reads no quote, so a `~~~` fence or an indent inside one is not code here. A leading severity
    line is left out too where other words follow. A collapsed section's text moves behind the rest.
    A comment of markup alone, or one this trips on, reads as its raw text.
    """
    try:
        words = read_words(body, login)
    except Exception:  # noqa: BLE001 - A gate prints this line, so no body may stop it.
        words = ""
    return words if has_words(words) else " ".join(body.split())


def thread_words(thread: Node) -> str:
    """`finding_words` of a thread's opening comment."""
    body = adapter.first_comment(thread).get("body") or ""
    return finding_words(body, adapter.thread_author(thread))
