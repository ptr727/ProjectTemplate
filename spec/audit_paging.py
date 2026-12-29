"""The audit's `gh` listing reads: one response that must not be empty, and a REST listing read a page at a time."""

import itertools
from collections.abc import Callable
from typing import Any


def listed(read: Callable[[str], Any], path: str) -> list[Any]:
    """`read(path)`, where an empty response body is a failed read rather than an empty listing."""
    batch: list[Any] | None = read(path)
    if batch is None:
        raise RuntimeError(f"gh api {path}: returned an empty response")
    return batch


def paged(
    read: Callable[[str], Any],
    path: str,
    size: int,
    accept: Callable[[Any, int], list[Any]] | None = None,
) -> list[Any]:
    """Every item of the listing at `path`, asked `size` at a time until a short page.

    `page=` is the last query parameter. `accept(response, page)` turns a response into its items
    or raises. Without it an empty response raises, per listed.
    """
    items: list[Any] = []
    joiner = "&" if "?" in path else "?"
    for page in itertools.count(1):
        url = f"{path}{joiner}per_page={size}&page={page}"
        batch = listed(read, url) if accept is None else accept(read(url), page)
        items += batch
        if len(batch) < size:
            break
    return items
