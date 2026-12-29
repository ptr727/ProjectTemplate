"""Whether an operational repository's AGENTS.md declares its workflow model, for spec/audit.py.

Only the repository's own part of the file is read, since each carried section reads the same in every repository.
"""

from __future__ import annotations

import re
from typing import Any

from fidelity_text import strip_sections

DOCUMENT = "AGENTS.md"
DECLARATION = re.compile(
    r"(?<![^\W_])operational[*_`]*\s+(?:repository|repo)(?![^\W_])", re.IGNORECASE
)


def declares(own: str, consumer: str) -> bool:
    """Whether one paragraph of `own` calls the repository operational and names `consumer`."""
    paragraphs = (" ".join(p.split()) for p in re.split(r"\n\s*\n", own))
    return any(DECLARATION.search(p) and consumer.casefold() in p.casefold() for p in paragraphs)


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
    if declares(strip_sections(text, run.baseline[path][2]), consumer):
        return []
    return [
        (
            "DRIFT",
            f"workflow-model: {path} declares no operational model - add one paragraph outside its carried sections that says this is an operational repository and names its consumer, {consumer!r} (GOVERNANCE.md, Operational Repositories)",
        )
    ]
