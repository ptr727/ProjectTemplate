"""The carried hook helper, judged for spec/audit.py against its catalog snippet.

A repo keeps the helper at its root, and its absence is parity.hooks's to judge, so only a tracked copy is read.
A copy under the former name is filenaming.scripts's to report, so this reads only the current name.
spec/audit.py passes in its verbatim comparison, since importing it here would be circular.
"""

from collections.abc import Callable
from typing import Any

HELPER = "hub_fetch_run.py"
FORMER = "hub-fetch-run.py"
SNIPPET = "catalog/snippets/hub_fetch_run.py"
FORMER_SNIPPET = "catalog/snippets/hub-fetch-run.py"


def helper_findings(
    run: Any, check_verbatim: Callable[..., list[tuple[str, str]]]
) -> list[tuple[str, str]]:
    """A root copy is check_verbatim's, with the snippet's revisions under its former path counting as past ones.

    The snippet's history starts at its rename, which changed its text, so a pre-rename copy renamed by hand is stale only through them.
    """
    if run.tree is None or HELPER not in run.tree:
        return []
    text: str | None = run.read_text(HELPER)
    if text is None:
        return [run.unread("verbatim", HELPER, f"compare it with {SNIPPET}")]
    return check_verbatim(HELPER, text, SNIPPET, former_rels=(FORMER_SNIPPET,))
