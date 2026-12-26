"""Text the hub has replaced and a carried copy still holds, found for spec/audit.py's files.intent check.

The date comparison beside it in spec/audit.py clears on any later commit to the copy, and this does not.
spec/audit.py passes in its own readers, since importing it here would be circular.
"""

import functools
import re
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from typing import Any

from fidelity_text import normalize, strip_sections

MIN_WORDS = 5
_WORD = re.compile(r"[A-Za-z]{2,}")
_MARKERS = re.compile(r"^\s*(?:(?://|[-*+#>]+|\d+\.)\s+)+")
_LINK_DEFINITION = re.compile(r"\[[^\]]+\]:\s")

Revisions = Callable[..., Sequence[tuple[str, str, str | None]]]


def _lines(text: str) -> list[str]:
    """Each non-blank line of `text`, normalized, without its list or comment marker and with whitespace folded."""
    folded = (" ".join(_MARKERS.sub("", ln).split()) for ln in normalize(text).split("\n"))
    return [ln for ln in folded if ln]


@functools.cache
def _substantive(texts: tuple[str | None, ...]) -> frozenset[str]:
    """Every line of `texts` but a link definition and one under MIN_WORDS, which a repository can hold on its own account."""
    held = {ln for text in texts if text is not None for ln in _lines(text)}
    return frozenset(
        ln for ln in held if len(_WORD.findall(ln)) >= MIN_WORDS and not _LINK_DEFINITION.match(ln)
    )


def held_lines(
    text: str,
    canonicals: Sequence[tuple[str, str | None]],
    revisions: Revisions,
    verbatim: Iterable[str] = (),
) -> list[str]:
    """The lines of `text`, outside its `verbatim` sections, that a `(path, anchor)` of `canonicals` once held and none now does.

    `revisions(path, anchor)` gives a canonical's `(date, sha, text)` triples, newest first, narrowed to that anchor.
    A line the hub only moved, re-indented, or rewrapped is still in the current text, so it is not replaced.
    """
    past: set[str] = set()
    current = []
    for path, anchor in canonicals:
        past |= _substantive(tuple(t for _, _, t in revisions(path, anchor)[1:]))
        current += [" ".join(_lines(t or "")) for _, _, t in revisions(path, None)[:1]]
    lines = dict.fromkeys(_lines(strip_sections(text, verbatim)))
    return [ln for ln in lines if ln in past and not any(ln in c for c in current)]


def reference_trails(
    run: Any,
    applies: Callable[[Any, Any], bool],
    revisions: Revisions,
    last_change: Callable[[str], tuple[str, str]],
) -> dict[str, tuple[Any, ...]]:
    """`{path: trail}`, each as spec/audit.py's intent_trail() answers, for the presence files read whose units name a hub `reference`.

    Such a file is judged by the lines its references replaced alone, never by date. Units sharing a path are judged together.
    """
    named: dict[str, list[str]] = {}
    for item in run.spec["files"]["baseline"]:
        presence = item.get("fidelity", "presence") == "presence"
        if presence and item.get("reference") and applies(item.get("appliesTo", "*"), run.sel):
            named.setdefault(item["path"], []).append(item["reference"])
    trails: dict[str, tuple[Any, ...]] = {}
    for path, references in named.items():
        held = held_lines(run.content.get(path) or "", [(r, None) for r in references], revisions)
        if held:
            changes = [last_change(r) for r in references]
            date, sha = max(changes, key=lambda change: datetime.fromisoformat(change[0]))
            trails[path] = (" and ".join(references), (None, date, sha), None, held)
    return trails
