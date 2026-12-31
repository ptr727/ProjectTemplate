"""How one round's file table is matched to the files a pull request changes, for `pr_review.py`.

It takes the reading and the file list a caller already holds, and makes no call of its own. A
row naming only a path in `gone` leaves the match, for a caller that took that file out.
"""

from __future__ import annotations

from typing import NamedTuple

import pr_review_copilot as adapter
from pr_review_payload import Node


class Fit(NamedTuple):
    """A file table against the changed files.

    `named` is the rows left to match, and `kept` the changed files they have to name. `skipped`
    counts the files the table may leave out under `adapter.left_out`. `noted` is the rows for a
    changed file that are noted as possibly not reviewed.
    """

    named: tuple[str, ...]
    kept: list[str]
    skipped: int
    noted: tuple[str, ...]

    @property
    def same_files(self) -> bool:
        """Whether the table names exactly the files it has to, whatever its rows note."""
        return table_matches(self.named, self.kept)

    def reason(self, where: str) -> str:
        """What the table on `where` shows, or why it stands in for nothing."""
        left = f", {self.skipped} more with no changed line left out" if self.skipped else ""
        noted = f"reads {len(self.noted)} of its rows as possibly not reviewed ({', '.join(self.noted)})"
        if not self.same_files:
            return (
                f"the table on {where} names {len(self.named)} path(s) where the pull request "
                f"changes {len(self.kept)} file(s){left}, and the two sets differ"
            ) + (f", and it {noted}" if self.noted else "")
        if self.noted:
            return f"the table on {where} {noted}"
        return f"the table on {where} names exactly the {len(self.kept)} changed file(s){left}"


def table_matches(named: tuple[str, ...], changed: list[str]) -> bool:
    """Whether a file table names exactly the changed files, a glob row matching what it names."""
    return all(any(adapter.row_names(e, p) for e in named) for p in changed) and all(
        any(adapter.row_names(e, p) for p in changed) for e in named
    )


def fit(found: adapter.Reading, files: list[Node], changed: list[str], gone: frozenset[str]) -> Fit:
    """The table `found` carries against `changed`, `files` being each changed file's counts."""
    named = adapter.rows_left(found.table or (), changed, gone)
    skip = adapter.left_out(named, files)
    noted = adapter.rows_left(found.table_unread, changed, gone)
    return Fit(named, [p for p in changed if p not in skip], len(skip), noted)


def omitted(found: adapter.Reading, files: list[Node], gone: frozenset[str]) -> tuple[str, ...]:
    """The changed files outside `gone` that the table `found` carries leaves out.

    Empty where a row names no changed path.
    """
    nodes = [n for n in files if n.get("path") not in gone]
    changed = [n["path"] for n in nodes if n.get("path")]
    named = adapter.rows_left(found.table or (), changed, gone)
    left = [p for p in changed if not any(adapter.row_names(e, p) for e in named)]
    if not table_matches(named, [p for p in changed if p not in left]):
        return ()
    return tuple(p for p in left if p not in adapter.left_out(named, nodes))


def names(found: adapter.Reading, path: str) -> bool:
    """Whether the table `found` carries names `path` in a row not noted as possibly unreviewed."""
    return any(adapter.row_names(e, path) for e in found.table or ()) and not any(
        adapter.row_names(e, path) for e in found.table_unread
    )
