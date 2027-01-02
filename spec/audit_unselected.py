"""Fixed content a repository still holds though no spec/files.json selector matches it any more, for spec/audit.py.

A registry change, such as a narrower publicInteraction, leaves such a copy behind.
Only a verbatim file and a manifest-owned tree are judged.
A repository can need any other declared file on its own account, such as a global.json for a tool outside its types.
spec/audit.py passes in its own readers, since importing it here would be circular.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable
from typing import Any

import audit_develop
from audit_dependabot import stale_exemptions
from audit_pyconfig import CODE_SPAN
from fidelity_text import normalize_line_endings

ROOT = pathlib.Path(__file__).resolve().parent.parent
CHECK_ID = "hubonly.unselected"
UNSELECTED = "no spec/files.json selector matches this repository for it"
RECHECK = "where the repository should still carry it, correct its registry entry instead"


def unselected_sources(
    files: dict[str, Any], sel: set[str], tree: set[str], applies: Callable[[Any, set[str]], bool]
) -> dict[str, str]:
    """`{path: hub source}` for each fixed path in `tree` that the manifest declares for other repositories only."""
    found: dict[str, str] = {}
    for item in files["baseline"]:
        path = item["path"]
        fixed = item.get("fidelity") == "verbatim" and path in tree
        if fixed and not applies(item.get("appliesTo", "*"), sel):
            found[path] = item.get("reference") or path
    for declaration in files.get("trees", []):
        if applies(declaration.get("appliesTo", "*"), sel):
            continue
        target = declaration["target"].rstrip("/") + "/"
        source = declaration["source"].rstrip("/") + "/"
        for path in tree:
            if path.startswith(target):
                found[path] = source + path.removeprefix(target)
    return {path: found[path] for path in sorted(found)}


def findings(
    run: Any,
    applies: Callable[[Any, set[str]], bool],
    matches_hub_history: Callable[[str, str], bool],
    spanned_notes: Callable[..., tuple[list[tuple[str, str]], list[list[str]]]],
) -> list[tuple[str, str]]:
    """A copy matching a hub version, the develop tip included, is owed a deletion, and any other is owed a read.

    A driftNote naming (hubonly.unselected) and the path as a code span records a copy the maintainer lets the repository keep.
    An unreadable file tree is hubonly.carried's to report.
    """
    if run.tree is None:
        return []
    held = unselected_sources(run.spec["files"], run.sel, run.tree, applies)
    out, spans = spanned_notes(run.entry, CHECK_ID, CODE_SPAN, "path")
    stale, kept = stale_exemptions(spans, set(held), CHECK_ID, "path(s) this check", str)
    out += stale
    for path in [p for p in held if p not in kept]:
        copy: str | None = run.read_text(path)
        if copy is None:
            out.append(run.unread("hub-only", path, "compare it with past hub versions"))
            continue
        ahead = audit_develop.text(ROOT, held[path])
        is_ahead = ahead is not None and normalize_line_endings(copy) == normalize_line_endings(
            ahead
        )
        if is_ahead or matches_hub_history(copy, held[path]):
            text = f"hub-only: delete this repo's {path} - {UNSELECTED}, and this copy matches a hub version (compare the copy on the branch the deletion is made on too, and {RECHECK})"
        else:
            text = f"hub-only: {path} - {UNSELECTED}, but this copy matches no hub version, so report it to the maintainer rather than deleting it ({RECHECK}, and where the maintainer keeps the copy, record a driftNote naming ({CHECK_ID}) and `{path}` as a code span)"
        out.append(("DRIFT", text))
    return out
