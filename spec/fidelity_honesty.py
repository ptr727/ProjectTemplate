#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2", "pyyaml==6.0.3"]
# ///
"""Fidelity-honesty analysis: check the manifest's declared fidelities against fleet reality.

Read-only, owner-run, not wired into CI. Reuses spec/audit.py's fleet machinery (gh, content_hash,
git history, selectors) - import-safe because audit.py guards its main.

The verbatim engine verifies a unit's *content* against the canonical (declared -> hashed). This tool
verifies the *classifications themselves* (declared -> checked), the same declared-to-verified leap one
level up. It answers two questions the audit cannot:

  1. Which `intent` units are actually content-identical (after EOL, action-pin, and job-`needs:` normalization) across the whole fleet? Those are candidates to
     promote to `verbatim` - they would gain free drift-detection (a stale-but-present copy is invisible
     under intent, caught under verbatim). This is the class that hid the configure.sh drift.
     A unit declaring `repoOwnedKeys` is never a candidate, since verbatim would overwrite the repo's own values.
  2. Which `verbatim` units have a downstream copy that diverges in a NON-stale way? That is either a
     mis-set label (the content legitimately varies -> should be intent) or real drift to chase.

It also runs a manifest-gap pass over the whole fleet. A gap is a file the hub tracks and the manifest does not
declare, or one the ledger retires, that a repo carries anyway. It is hub-hosted or retired content in a repo that should not hold it (exactly the
configure.sh / settings.json bug). Each gap names its carriers, so a `retire` disposition reads as a deletion work list.

Usage: uv run --no-project --script spec/fidelity_honesty.py [--report]
"""

import argparse
import sys
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from fidelity_text import extract_section
from secret_names import contents_text, ground_branch_of

if TYPE_CHECKING:
    import audit as _audit_module

    class _Audit(Protocol):
        """The part of spec/audit.py this tool reads, where most functions declare no types."""

        ROOT: Path

        def load(self, rel: str) -> Any: ...

        def gh(self, path: str, *, ok404: bool = False) -> Any: ...

        def read_baseline_file(self, slug: str, ref: str, path: str) -> Any: ...

        def hub_repo_name(self) -> str: ...

        def repo_slug(self, entry: dict[str, Any]) -> str: ...

        def repo_selectors(self, entry: dict[str, Any]) -> set[str]: ...

        def applies(self, applies_to: str | list[str], sel: set[str]) -> bool: ...

        def content_hash(self, text: str) -> str: ...

        def history_keys(self, past_texts: Iterable[str | None]) -> set[str]: ...

        def git_file_history(self, rel_path: str) -> list[str]: ...

        def repo_tree(self, slug: str, ground_head: dict[str, Any]) -> set[str] | None: ...

        def deletion_candidates(self, spec: dict[str, Any]) -> AbstractSet[str]: ...

        def gap_rows(
            self, ledger: dict[str, Any]
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]: ...

        def repo_kept_paths(self, spec: dict[str, Any], name: str) -> set[str]: ...

    audit: _Audit = _audit_module
else:
    import audit  # sibling, import-safe (its main is guarded)

REPORT_PATH = "reports/divergences.md"  # the generated, checked-in burn-down report (--report)


SECTION_SEP = " > "  # joins a file path and a verbatim section name into one unit label (path > section), ASCII


# A checked unit's label and declared fidelity.
Unit = dict[str, str]
# The repository names in each bucket a unit's copies sort into.
Spread = dict[str, list[str]]


def fetch(slug: str, path: str, ref: str) -> str | None:
    """Decoded downstream file content at path, or None if absent / not inline."""
    return contents_text(audit.read_baseline_file(slug, ref, path))


def check_units(
    spec: dict[str, Any],
) -> Iterator[
    tuple[str, str, str | list[str], str | list[str], str, str, Callable[[str], str | None] | None]
]:
    """Yield the fleet's check units - whole intent/verbatim files, plus each verbatim section of any file.

    Each is (label, fidelity, entry_appliesTo, section_appliesTo, downstream_path, canonical_path, extract).
    downstream_path is the entry's `path`, where the repo's copy lives. canonical_path is the hub's
    canonical (the `reference` snippet for a reference-backed unit, else the same path). extract is None for a
    whole file, or a section extractor for a verbatim section (the region is compared, not the whole file).
    """
    baseline: list[dict[str, Any]] = spec["files"]["baseline"]
    for e in baseline:
        fid: str | None = e.get("fidelity")
        if fid in ("intent", "verbatim"):
            yield (
                e["path"],
                fid,
                e.get("appliesTo", "*"),
                "*",
                e["path"],
                e.get("reference") or e["path"],
                None,
            )
        sections: object = e.get("sections")
        if not isinstance(sections, list):
            continue
        for elt in sections:
            if (
                isinstance(elt, dict)
                and elt.get("fidelity") == "verbatim"
                and isinstance(elt.get("name"), str)
                and elt["name"]
            ):
                name: str = elt["name"]

                def extract(text: str, section: str = name) -> str | None:
                    return extract_section(text, section)

                yield (
                    f"{e['path']}{SECTION_SEP}{name}",
                    "verbatim",
                    e.get("appliesTo", "*"),
                    elt.get("appliesTo", "*"),
                    e["path"],
                    e.get("reference") or e["path"],
                    extract,
                )


def fidelity_pass(
    spec: dict[str, Any],
) -> tuple[list[tuple[Unit, Spread | None]], list[tuple[Unit, Spread]], list[tuple[Unit, Spread]]]:
    defaults: dict[str, Any] = spec["registry"].get("defaults", {})
    repos: list[dict[str, Any]] = [
        r for r in spec["registry"]["repos"] if r.get("status") == "cataloged"
    ]

    spreads: list[tuple[Unit, Spread | None]] = []  # (unit dict, spread dict) for the full table
    promote: list[tuple[Unit, Spread]] = []  # intent units that are uniform fleet-wide
    mislabel: list[tuple[Unit, Spread]] = []  # verbatim units that diverge non-stale
    owned: set[str] = {e["path"] for e in spec["files"]["baseline"] if e.get("repoOwnedKeys")}

    for label, fid, ent_ap, sec_ap, down_path, canon_path, extract in check_units(spec):
        unit: Unit = {"path": label, "fidelity": fid}
        canon_raw: str | None
        try:
            canon_raw = (audit.ROOT / canon_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            canon_raw = None
        canon = (
            None if canon_raw is None else (canon_raw if extract is None else extract(canon_raw))
        )
        if canon is None:
            spreads.append((unit, None))
            continue
        canon_hash = audit.content_hash(canon)
        history = audit.history_keys(
            t if extract is None else extract(t) for t in audit.git_file_history(canon_path)
        )
        spread: Spread = {"match": [], "stale": [], "differs": [], "absent": [], "unavailable": []}
        for r in repos:
            sel = audit.repo_selectors(r)
            if not (audit.applies(ent_ap, sel) and audit.applies(sec_ap, sel)):
                continue
            text = fetch(
                audit.repo_slug(r),
                down_path,
                ground_branch_of(r, defaults=defaults),
            )
            if (
                text is None
            ):  # missing (404) or present-but-non-inline (too large / encoding "none")
                spread["unavailable"].append(r["name"])
                continue
            region = text if extract is None else extract(text)
            if region is None:
                # The file is carried but the section's heading is not there at all.
                # That is a section the repo never received rather than one it edited.
                # The two want opposite responses, since an edit is reconciled and an absence is carried.
                # Bucketing it with "differs" reported seventeen repos as hand-modified for a section they were never given.
                # A newly added section reads that way in every repo on the day it lands.
                # An absent section contributes nothing to `history` either, so it can never read as stale.
                spread["absent"].append(r["name"])
                continue
            dh = audit.content_hash(region)
            if dh == canon_hash:
                spread["match"].append(r["name"])
            elif dh in history:
                spread["stale"].append(r["name"])
            else:
                spread["differs"].append(r["name"])
        spreads.append((unit, spread))
        # A verbatim candidate has no hand-modified copy, meaning an empty "differs", and at least one confirmed match with the current canonical.
        # Stale copies do not disqualify it, since verbatim would flag them as stale and owing a re-vendor, which is the point.
        # A unit that is entirely stale or unavailable is not confirmed uniform.
        # An absent section does not disqualify it either, for the same reason an unavailable file does not.
        # Neither is evidence that a repo decided something locally, and only such evidence argues against promotion.
        # Treating absence as disqualifying would be the same conflation this bucket was split out to end.
        if fid == "intent" and label not in owned and spread["match"] and not spread["differs"]:
            promote.append((unit, spread))
        if fid == "verbatim" and spread["differs"]:
            mislabel.append((unit, spread))
    return spreads, promote, mislabel


def manifest_gap_pass(
    spec: dict[str, Any],
) -> tuple[dict[str, list[str]], list[str], dict[str, list[str]]]:
    """Deletion candidates, mapped to every cataloged repo that carries one.

    Those are the hub-tracked files the manifest leaves undeclared, and every path the ledger retires.
    Only a `retire` disposition asserts the deletion, so the rest are triaged in the ledger.

    Read fleet-wide rather than against a single reference adopter. A gap is a repo-by-repo fact, so one
    adopter answers only for its own tree. A file five repos carry and that adopter does not was invisible.
    That is the shape of the deletion this pass exists to find. Widening it also makes the result a work
    list rather than a hint, since the carriers are named.
    A repo whose tree cannot be read in full is reported rather than skipped. The reason is that an unread
    tree contributes no gaps and reads exactly like a repo that carries none.
    A copy a scoped `accepted` row lets its repo keep is returned apart, as the third value.
    """
    candidates = audit.deletion_candidates(spec)
    gaps: dict[str, list[str]] = {}
    kept: dict[str, list[str]] = {}
    unreadable: list[str] = []
    repos: list[dict[str, Any]] = spec["registry"]["repos"]
    for entry in repos:
        if entry.get("status") != "cataloged" or entry.get("name") == audit.hub_repo_name():
            continue
        slug = audit.repo_slug(entry)
        ground: str = ground_branch_of(entry, defaults=spec["registry"].get("defaults", {}))
        br: dict[str, Any] | None = audit.gh(f"repos/{slug}/branches/{ground}", ok404=True)
        carried = audit.repo_tree(slug, br) if br else None
        if carried is None:
            unreadable.append(entry["name"])
            continue
        own = audit.repo_kept_paths(spec, entry["name"])
        for path in carried & candidates:
            (kept if path in own else gaps).setdefault(path, []).append(entry["name"])
    return (
        {p: sorted(r) for p, r in sorted(gaps.items())},
        unreadable,
        {p: sorted(r) for p, r in sorted(kept.items())},
    )


def load_ledger() -> dict[str, Any]:
    """The curated disposition ledger, empty if absent (each verbatim divergence and manifest gap then reads as untriaged).

    Normalized so a malformed file (non-object root, or a non-array dispositions/gaps) degrades to an empty
    section rather than crashing render_report. validate.py reports the malformation loudly in CI.
    """
    led: object
    try:
        led = audit.load("spec/divergences.json")
    except FileNotFoundError:
        led = {}
    if not isinstance(led, dict):
        led = {}
    for key in ("dispositions", "gaps"):
        if not isinstance(led.get(key), list):
            led[key] = []
    return led


def _fmt(repos: Collection[str]) -> str:
    return ", ".join(sorted(repos)) if repos else "-"


def render_report(
    spreads: Collection[tuple[Unit, Spread | None]],
    promote: Collection[tuple[Unit, Spread]],
    gaps: Mapping[str, list[str]],
    unreadable: Collection[str],
    ledger: dict[str, Any],
    kept: Mapping[str, list[str]],
) -> str:
    """Join the live passes against the curated ledger into the checked-in burn-down Markdown.

    A recorded disposition still matching a live divergence is a burn-down row. A live divergence (a
    verbatim hand-modification, or a manifest gap) with no disposition reads UNTRIAGED. A disposition is
    resolved only when every recorded repo now matches the canonical. A repo that went unavailable
    (deleted, renamed, or too large to fetch inline) is unverified, not resolved, so it stays on the row.
    Verbatim stale copies are the mechanical re-vendor list (the audit already flags them), kept separate.
    """
    spread_by_path = {e["path"]: sp for e, sp in spreads if sp is not None}

    def buckets(path: str) -> tuple[set[str], set[str], set[str]]:
        # The three repo sets for a unit, being still divergent, confirmed match, and unavailable.
        # Unavailable is held apart from match, since an absent copy cannot confirm a divergence was fixed.
        sp = spread_by_path.get(path)
        if not sp:
            return set(), set(), set()
        return (
            set(sp["differs"]) | set(sp["stale"]) | set(sp["absent"]),
            set(sp["match"]),
            set(sp["unavailable"]),
        )

    # Keep only well-formed entries so --report degrades cleanly on a hand-malformed ledger rather than raising KeyError or TypeError downstream.
    # The validate.py gate reports the malformation loudly in CI.
    dispositions: list[dict[str, Any]] = [
        d
        for d in ledger.get("dispositions", [])
        if isinstance(d, dict)
        and isinstance(d.get("path"), str)
        and isinstance(d.get("repos"), list)
        and d["repos"]
        and all(isinstance(r, str) for r in d["repos"])
        and isinstance(d.get("disposition"), str)
        and isinstance(d.get("reason"), str)
    ]
    fleet_gaps, scoped_gaps = audit.gap_rows(ledger)
    gap_entries = [g for g in fleet_gaps if isinstance(g.get("reason"), str)]
    gap_disp: dict[str, dict[str, Any]] = {g["path"]: g for g in gap_entries}
    # Maps each path to the repos that carry a disposition, to find the untriaged remainder.
    covered: dict[str, set[str]] = {}
    for d in dispositions:
        covered.setdefault(d["path"], set()).update(d["repos"])

    # Untriaged: verbatim hand-modifications with no disposition, and live gaps with no gap disposition.
    # Verbatim-only by design, since an intent unit's byte diff is expected and is judged by meaning.
    # Only a verbatim hand-modification with no recorded disposition is therefore a genuine anomaly worth surfacing.
    untriaged_files: list[tuple[str, list[str]]] = []
    untriaged_absent: list[tuple[str, list[str]]] = []
    live: list[str] | None
    gone: list[str] | None
    unk: list[str] | None
    for e, sp in spreads:
        if sp is None or e["fidelity"] != "verbatim":
            continue
        rest = sorted(set(sp["differs"]) - covered.get(e["path"], set()))
        if rest:
            untriaged_files.append((e["path"], rest))
        gone = sorted(set(sp["absent"]) - covered.get(e["path"], set()))
        if gone:
            untriaged_absent.append((e["path"], gone))
    untriaged_gaps = [g for g in gaps if g not in gap_disp]

    order = ["re-vendor", "upstream-candidate", "investigate", "track", "retire", "accepted"]
    by_disp: dict[
        str, list[tuple[dict[str, Any], list[str] | None, list[str] | None, list[str] | None]]
    ] = {k: [] for k in order}
    resolved: list[dict[str, Any]] = []
    for d in dispositions:
        dset = set(d["repos"])
        div, matched, unavail = buckets(d["path"])
        live = sorted(dset & div)
        gone = sorted(dset & matched)
        unk = sorted(dset & unavail)
        if not live and not unk:  # every recorded repo now matches the canonical
            resolved.append(d)
            continue
        by_disp.setdefault(d["disposition"], []).append((d, live, gone, unk))
    for g in gap_entries:  # a gap disposition stays live while the file is still an untracked gap
        if g["path"] in gaps:
            by_disp.setdefault(g["disposition"], []).append((g, None, None, None))
    for g in scoped_gaps:
        named = set(g["repos"])
        live = sorted(named & set(kept.get(g["path"], [])))
        unk = sorted(named & set(unreadable))
        if not live and not unk:
            resolved.append(g)
        elif isinstance(g.get("reason"), str):
            gone = sorted(named - set(live) - set(unk))
            by_disp.setdefault(g["disposition"], []).append((g, live, gone, unk))

    out: list[str] = []
    w = out.append
    w("# Fleet divergence report")
    w("")
    w(
        "Generated by `uv run --no-project --script spec/fidelity_honesty.py --report` - do not hand-edit. Curate dispositions in [`spec/divergences.json`][ledger] and regenerate. Each row reflects a repo's ground-truth branch at generation time. Git dates this file."
    )
    w("")

    w("## Burn-down")
    w("")
    if not any(by_disp[k] for k in by_disp):
        w("_Nothing recorded and live._")
        w("")
    for k in order:
        rows = by_disp.get(k, [])
        if not rows:
            continue
        w(f"### {k}")
        w("")
        for entry, live, gone, unk in rows:
            trk = f" (tracking: {entry['tracking']})" if entry.get("tracking") else ""
            if (
                live is None
            ):  # a manifest-gap disposition, whose carriers come from the gap pass rather than from the ledger row
                w(
                    f"- **{entry['path']}** (manifest gap, carried by {_fmt(gaps.get(entry['path'], []))}){trk} - {entry['reason']}"
                )
            else:
                extra = f" _(recorded {_fmt(gone)} now resolved)_" if gone else ""
                extra += f" _(unavailable, unverified: {_fmt(unk)})_" if unk else ""
                w(
                    f"- **{entry['path']}** - {_fmt(live) if live else '(none live)'}{trk}{extra} - {entry['reason']}"
                )
        w("")

    w("## Untriaged - add a disposition to `spec/divergences.json`")
    w("")
    if not untriaged_files and not untriaged_absent and not untriaged_gaps:
        w("_None - every live divergence has a recorded disposition._")
        w("")
    else:
        for path, repos in untriaged_files:
            w(f"- **{path}** - hand-modified in {_fmt(repos)} (verbatim canonical)")
        for path, repos in untriaged_absent:
            w(
                f"- **{path}** - **not carried** by {_fmt(repos)}, so the section never arrived rather than being edited (verbatim canonical)"
            )
        for path in untriaged_gaps:
            w(
                f"- **{path}** - hub-hosted and undeclared in the manifest, carried by {_fmt(gaps.get(path, []))}"
            )
        w("")

    if unreadable:
        w(
            f"**Tree unreadable, so no manifest gap was measured for {_fmt(unreadable)}.** An unread tree contributes no gaps and reads exactly like a repo carrying none, so it is named rather than counted as clean."
        )
        w("")

    w("## Mechanical re-vendor (verbatim stale copies)")
    w("")
    w(
        "A past hub revision, not the current canonical - the audit already flags these as DRIFT. Copy the current file down. No judgment needed."
    )
    w("")
    stale_rows = [
        (e["path"], sp["stale"])
        for e, sp in spreads
        if sp is not None and e["fidelity"] == "verbatim" and sp["stale"]
    ]
    if not stale_rows:
        w("_None._")
    for path, repos in stale_rows:
        w(f"- **{path}** ({len(repos)}): {_fmt(repos)}")
    w("")

    w("## Promote candidates (intent uniform -> verbatim)")
    w("")
    if not promote:
        w(
            "_None - no intent unit without `repoOwnedKeys` is currently fleet-uniform with the canonical._"
        )
    for e, sp in promote:
        w(f"- **{e['path']}**: {len(sp['match'])} match, {len(sp['stale'])} stale, 0 hand-modified")
    w("")

    if resolved:
        w("## Resolved (recorded but no longer live - remove from the ledger)")
        w("")
        for d in resolved:
            w(f"- **{d['path']}** - {_fmt(d['repos'])} ({d['disposition']})")
        w("")

    # Reference-link definitions live at the bottom of the document.
    w("[ledger]: ../spec/divergences.json")
    return "\n".join(out).rstrip() + "\n"


def load_spec() -> dict[str, Any]:
    """The registry, the manifest, and the ledger the gap pass reads its retired paths from."""
    return {
        "registry": audit.load("registry/repos.json"),
        "files": audit.load("spec/files.json"),
        "divergences": load_ledger(),
    }


def main(argv: Iterable[str] = ()) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--report", action="store_true", help=f"write {REPORT_PATH} rather than print"
    )
    report_mode: bool = parser.parse_args(list(argv)).report
    spec = load_spec()
    spreads, promote, mislabel = fidelity_pass(spec)
    gaps, unreadable, kept = manifest_gap_pass(spec)

    if report_mode:
        content = render_report(spreads, promote, gaps, unreadable, spec["divergences"], kept)
        # LF matches the fleet default, since reports/*.md is LF.
        # Bytes are written so the local platform does not re-translate them.
        # Git dates the file, so no timestamp is embedded, which would churn on every regeneration.
        (audit.ROOT / REPORT_PATH).write_bytes(content.encode("utf-8"))
        print(f"Wrote {REPORT_PATH} ({len(content.splitlines())} lines)")
        return 0

    print("== Per-unit fleet spread (ground-truth branch per repo) ==")
    print("   fidelity path :: match / stale / differs / absent-section / file-unavailable")
    for e, spread in spreads:
        if spread is None:
            print(f"   {e.get('fidelity'):8} {e['path']} :: canonical unreadable at hub - skipped")
            continue
        print(
            f"   {e['fidelity']:8} {e['path']} :: "
            f"{len(spread['match'])} / {len(spread['stale'])} / {len(spread['differs'])} / "
            f"{len(spread['absent'])} / {len(spread['unavailable'])}"
        )

    print(
        "\n== INTENT units with no divergent copy (verbatim-appropriate) -> candidates to promote to VERBATIM =="
    )
    print(
        "   (>=1 confirmed match, 0 hand-modified. Any stale/unavailable copy is shown per unit and would"
    )
    print("    re-vendor under verbatim - the drift intent cannot catch)")
    if not promote:
        print("   none")
    for e, spread in promote:
        print(
            f"   {e['path']}: {len(spread['match'])} match, {len(spread['stale'])} stale, "
            f"{len(spread['unavailable'])} unavailable, 0 differ"
        )

    print("\n== VERBATIM units with NON-stale downstream divergence (mis-label or real drift) ==")
    if not mislabel:
        print("   none")
    for e, spread in mislabel:
        print(f"   {e['path']}: differs in {', '.join(spread['differs'])}")

    print(
        "\n== Manifest gap: hub-tracked files NOT in the manifest, or retired ones, that a repo carries anyway =="
    )
    if not gaps and not kept:
        print("   none - no cataloged repo carries a hub-hosted or retired file")
    for path, repos in gaps.items():
        print(f"   GAP  {path} :: {', '.join(repos)}")
    for path, repos in kept.items():
        print(f"   KEPT {path} :: {', '.join(repos)}")
    if unreadable:
        print(f"   tree unreadable, gap unmeasured: {', '.join(unreadable)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
