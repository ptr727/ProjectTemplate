#!/usr/bin/env python3
"""Hold each host CLAUDE.md block section to the governance section it says it is kept in sync with.

The host text is a condensed rewording, so the pin is a digest of the governance section rather than a
byte comparison. A moved digest fails here, and re-recording it in the pin file is the human review.
Every session on a host loads each block whole, so each block file is also held to a size limit.

Run as `uv run --no-project --with-requirements tests/requirements.txt python tests/test_claude_md_sync.py`,
or under `-m unittest discover -s tests` the same way.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import no_live_gh  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "spec"))
sys.path.insert(0, str(ROOT / "host-setup" / "agent-safety"))
import canonical_review as cr
import global_rules

KIT = ROOT / "host-setup" / "agent-safety" / "claude"
PINS = KIT / "claude-md-sections.json"
PINS_REL = PINS.relative_to(ROOT).as_posix()

SYNC_CLAIM = re.compile(r"\bkept in sync\b")

BLOCK_LIMITS = {"claude-md-safety.md": 14_000, "claude-md-fleet.md": 3_500}


def load_pairs() -> list[dict[str, Any]]:
    pairs: list[dict[str, Any]] = json.loads(PINS.read_text(encoding="utf-8"))["pairs"]
    return pairs


def file_units(*rels: str) -> dict[str, str]:
    """Every unit of these files in this checkout, read through `canonical_review.py`'s own reader."""
    return cr.build_units(dict.fromkeys(rels), cr.disk_reader(ROOT))[0]


def read_unit(key: str) -> str | None:
    """One unit's text by its `<path> > <section>` key, or None where the file or section is gone."""
    return file_units(key.partition(cr.SECTION_DELIM)[0]).get(key)


def drift(pairs: list[dict[str, Any]], read: Callable[[str], str | None]) -> list[str]:
    """One message per pair whose governance section is gone or no longer matches its pinned digest."""
    out: list[str] = []
    for pair in pairs:
        host, section, pinned = pair["host"], pair["section"], pair["digest"]
        text = read(section)
        if text is None:
            out.append(
                f"{section}, which {host} is kept in sync with, no longer exists."
                f" Re-pair the host section in {PINS_REL} with the section that now holds its rules, and review the two."
            )
            continue
        current = cr.digest(text)
        if current != pinned:
            out.append(
                f"{section} no longer matches the digest pinned beside {host} in {PINS_REL}"
                f" (pinned {pinned}, now {current})."
                " Re-recording that digest is the review step."
                " Read the section, confirm the host section contradicts none of its rules"
                " and that any short form there still protects on its own,"
                f" edit the host section where either fails, then record {current}."
            )
    return out


def unpaired(pairs: list[dict[str, Any]], units: dict[str, str]) -> tuple[list[str], list[str]]:
    """Host sections claiming sync with no pair, then pairs whose host section is gone or claims none."""
    claiming = {key for key, text in units.items() if SYNC_CLAIM.search(text)}
    pinned = {pair["host"] for pair in pairs}
    return sorted(claiming - pinned), sorted(pinned - claiming)


def block_names() -> list[str]:
    """Every block file the installer renders into the host file."""
    blocks: tuple[tuple[str, str], ...] = global_rules.load_kit().CLAUDE_MD_BLOCKS
    return [name for _, name in blocks]


def size_problems(sizes: dict[str, int], limits: dict[str, int]) -> list[str]:
    """One message per block with no limit or over it, then one per limit naming no block."""
    out: list[str] = []
    for name, size in sizes.items():
        limit = limits.get(name)
        if limit is None:
            out.append(
                f"{name} has no size limit. Add one to BLOCK_LIMITS close above its {size} characters."
            )
        elif size > limit:
            out.append(
                f"{name} holds {size} characters, over its limit of {limit}."
                " Every session on every host loads it whole."
                " Move text out of it, such as a long procedure into a fleet skill with a short binding rule left behind."
                " Never raise the limit."
            )
    out.extend(f"{name} has a size limit but is no block." for name in limits if name not in sizes)
    return out


class LiveTreeCase(unittest.TestCase):
    """The pin file and the size limits against this checkout's own sections and host blocks."""

    def test_every_pinned_section_matches_its_digest(self) -> None:
        messages = drift(load_pairs(), read_unit)
        self.assertEqual([], messages, "\n".join(messages))

    def test_every_section_claiming_sync_is_pinned(self) -> None:
        blocks = [(KIT / name).relative_to(ROOT).as_posix() for name in block_names()]
        units = file_units(*blocks)
        self.assertTrue(
            any(SYNC_CLAIM.search(text) for text in units.values()),
            "no host block section says it is kept in sync, so this check reads nothing",
        )
        unpinned_claims, unclaimed_pins = unpaired(load_pairs(), units)
        self.assertEqual(
            unpinned_claims, [], f"host sections claiming sync with no pair in {PINS_REL}"
        )
        self.assertEqual(
            unclaimed_pins, [], f"pairs in {PINS_REL} whose host section is gone or claims no sync"
        )

    def test_every_block_is_within_its_size_limit(self) -> None:
        sizes = {name: len((KIT / name).read_text(encoding="utf-8")) for name in block_names()}
        self.assertTrue(sizes, "the installer renders no block, so this check reads nothing")
        problems = size_problems(sizes, BLOCK_LIMITS)
        self.assertEqual([], problems, "\n".join(problems))


class SizeCase(unittest.TestCase):
    """Each finding of the size check, against crafted sizes."""

    def test_a_block_at_its_limit_reports_nothing(self) -> None:
        self.assertEqual([], size_problems({"a.md": 10}, {"a.md": 10}))

    def test_a_block_over_its_limit_says_to_move_text_out(self) -> None:
        [message] = size_problems({"a.md": 11}, {"a.md": 10})
        self.assertIn("a.md holds 11 characters, over its limit of 10", message)
        self.assertIn("Move text out of it", message)
        self.assertIn("Never raise the limit", message)

    def test_a_block_with_no_limit_is_named(self) -> None:
        [message] = size_problems({"a.md": 1, "new.md": 1}, {"a.md": 10})
        self.assertIn("new.md has no size limit", message)

    def test_a_limit_naming_no_block_is_named(self) -> None:
        [message] = size_problems({"a.md": 1}, {"a.md": 10, "gone.md": 10})
        self.assertIn("gone.md has a size limit but is no block", message)


class DriftCase(unittest.TestCase):
    """What a failing pin says, against crafted text."""

    PAIR: ClassVar[dict[str, str]] = {
        "host": "host.md > Host",
        "section": "GOVERNANCE.md > Rule",
        "digest": cr.digest("old text\n"),
    }

    def test_a_matching_section_reports_nothing(self) -> None:
        self.assertEqual([], drift([self.PAIR], lambda _key: "old text\n"))

    def test_a_line_ending_change_reports_nothing(self) -> None:
        self.assertEqual([], drift([self.PAIR], lambda _key: "old text\r\n"))

    def test_a_moved_digest_names_the_section_and_the_review_step(self) -> None:
        [message] = drift([self.PAIR], lambda _key: "new text\n")
        self.assertIn("GOVERNANCE.md > Rule", message)
        self.assertIn("host.md > Host", message)
        self.assertIn("Re-recording that digest is the review step", message)
        self.assertIn(cr.digest("new text\n"), message)

    def test_a_missing_section_names_it(self) -> None:
        [message] = drift([self.PAIR], lambda _key: None)
        self.assertIn("GOVERNANCE.md > Rule", message)
        self.assertIn("no longer exists", message)


class UnpairedCase(unittest.TestCase):
    """Each direction of the pairing check, against crafted units."""

    CLAIM = "These rules are kept in sync with a governance section.\n"

    def test_a_paired_claim_reports_nothing(self) -> None:
        units = {"host.md > A": self.CLAIM, "host.md > B": "no claim\n"}
        self.assertEqual(([], []), unpaired([{"host": "host.md > A"}], units))

    def test_a_claim_with_no_pair_is_named(self) -> None:
        self.assertEqual((["host.md > A"], []), unpaired([], {"host.md > A": self.CLAIM}))

    def test_a_pair_whose_host_claims_no_sync_is_named(self) -> None:
        units = {"host.md > A": "no claim\n"}
        self.assertEqual(([], ["host.md > A"]), unpaired([{"host": "host.md > A"}], units))

    def test_a_pair_whose_host_section_is_gone_is_named(self) -> None:
        self.assertEqual(([], ["host.md > Gone"]), unpaired([{"host": "host.md > Gone"}], {}))


if __name__ == "__main__":
    unittest.main()
