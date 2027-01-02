"""Whether an operational repository's AGENTS.md declares its workflow model, for spec/audit.py.

Only the repository's own part of the file is read, since each carried section reads the same in every repository.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import markdown_it
from audit_markdown import references
from fidelity_text import strip_sections
from markdown_it.renderer import RendererHTML
from markdown_it.token import Token

DOCUMENT = "AGENTS.md"
DECLARATION = re.compile(r"\bis an operational repo(?:sitory)?\b", re.IGNORECASE)
_MARKDOWN: markdown_it.MarkdownIt = markdown_it.MarkdownIt("commonmark").enable("table")


def paragraphs(own: str, refs: dict[str, Any]) -> list[str]:
    """The plain text of each paragraph, heading, and table cell in `own`, with `refs` resolving its links."""
    env: dict[str, Any] = {"references": dict(refs)}
    tokens: list[Token] = _MARKDOWN.parse(own, env)
    render: Callable[..., str] = RendererHTML().renderInlineAsText
    texts = (render(t.children, _MARKDOWN.options, env) for t in tokens if t.type == "inline")
    return [" ".join(text.split()) for text in texts]


def declares(own: str, consumer: str, refs: dict[str, Any]) -> bool:
    """Whether one paragraph of `own` says it is an operational repository and names `consumer`, at a word's start."""
    name = re.compile(r"(?<!\w)" + re.escape(consumer.casefold()))
    return any(DECLARATION.search(p) and name.search(p.casefold()) for p in paragraphs(own, refs))


def findings(run: Any, path: str) -> list[tuple[str, str]]:
    """DRIFT where the declaration GOVERNANCE.md "Operational Repositories" requires is missing.

    A missing file is files.presence's to report, and an entry naming no consumer is spec/validate.py's.
    """
    if path != DOCUMENT or "operational" not in run.sel:
        return []
    text = run.content[path]
    if text is None:
        return [run.unread("workflow-model", path, "find its workflow model declaration")]
    consumer = (run.entry.get("inPlaceConsumer") or {}).get("name", "maintainer")
    if declares(strip_sections(text, run.baseline[path][2]), consumer, references(text)):
        return []
    return [
        (
            "DRIFT",
            f"workflow-model: {path} declares no operational model - add one paragraph outside its carried sections that says this is an operational repository and names its consumer, {consumer!r} (GOVERNANCE.md, Operational Repositories)",
        )
    ]
