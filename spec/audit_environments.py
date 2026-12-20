"""The audit's secret-name checks: the repository stores and each deployment environment, each read against what it must hold.

secrets.names reads the names the repository's actions and dependabot stores hold, against what spec/secrets.json's
applicable mechanisms require and forbid. secrets.environments reads each deployment environment against the registry.

A registry `environments[]` entry declares the names its environment's two stores hold, in `secrets` and
`variables`, and an absent list declares an empty store. Every environment GitHub has is read, not only the
declared ones, so an environment the registry never names must hold nothing. That is what catches a
credential copied into an environment that must not have it.

Only names leave `gh`, through spec/resolve_secrets.py's read_names. The variables endpoint returns each value beside its name, so the projection to
`.name` runs inside `gh` and no value ever reaches this process. A failed read raises rather than
answering empty, since an empty answer would read as a store holding nothing and therefore as a pass.
"""

import urllib.parse
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from typing import Any

import resolve_secrets
import secret_names

Finding = tuple[str, str]
Reader = Callable[[str, str], list[str]]
KINDS = {"secrets": "secret", "variables": "variable"}
# GitHub caps the variables endpoint at 30 a page and the other two at 100, so --paginate walks the rest.
PAGE = {"environments": 100, "secrets": 100, "variables": 30}


def held(slug: str, read: Reader) -> dict[str, dict[str, set[str]]]:
    """Each live environment's secret and variable names, keyed by environment name and then by store."""
    live = {}
    for env in read(f"repos/{slug}/environments?per_page={PAGE['environments']}", "environments"):
        base = f"repos/{slug}/environments/{urllib.parse.quote(env, safe='')}"
        live[env] = {key: set(read(f"{base}/{key}?per_page={PAGE[key]}", key)) for key in KINDS}
    return live


def compare(
    declared: Mapping[str, Mapping[str, set[str]]],
    live: Mapping[str, Mapping[str, set[str]]],
    forbidden: AbstractSet[str] = frozenset(),
) -> list[Finding]:
    """The findings from comparing what each environment holds with what the registry declares it holds.

    A declared name the store lacks is DEFECT, and so is a name held as the other kind instead.
    A held name the declaration omits is DRIFT, whether or not the registry declares its environment.
    A declared environment GitHub lacks holds nothing, so each name it declares is missing.
    A forbidden name held in either store is DEFECT however it is declared, as it is in a repository store.
    """
    findings = []
    for env in sorted(set(declared) | set(live)):
        known = env in declared
        want = declared.get(env, {key: set() for key in KINDS})
        have = live.get(env, {key: set() for key in KINDS})
        for key, other in (("secrets", "variables"), ("variables", "secrets")):
            # A name held only as the other kind is one wrong-kind finding, not a missing one plus an unlisted one.
            swapped = (want[key] - have[key]) & (have[other] - want[other])
            for name in sorted(swapped):
                findings.append(
                    (
                        "DEFECT",
                        (
                            f"secrets: {name} in environment {env} is held as a {KINDS[other]} "
                            f"but declared as a {KINDS[key]}"
                        ),
                    )
                )
            absent = "" if env in live else " (the environment does not exist)"
            for name in sorted(want[key] - have[key] - swapped):
                findings.append(
                    (
                        "DEFECT",
                        f"secrets: {KINDS[key]} {name} missing from environment {env}{absent}",
                    )
                )
            for name in sorted(have[key] & forbidden):
                findings.append(
                    (
                        "DEFECT",
                        f"secrets: forbidden {KINDS[key]} {name} present in environment {env}",
                    )
                )
            # The reverse pairing, already reported above as the declared kind's wrong-kind finding.
            reported = (want[other] - have[other]) & (have[key] - want[key])
            where = (
                " is not in the registry's declaration for it (stale?)"
                if known
                else ", which the registry does not declare, so it must hold nothing"
            )
            for name in sorted(have[key] - want[key] - reported):
                findings.append(
                    ("DRIFT", f"secrets: {KINDS[key]} {name} in environment {env}{where}")
                )
    return findings


def declared_stores(entry: Mapping[str, Any]) -> dict[str, dict[str, set[str]]]:
    """Each environment the registry entry declares, with the names it declares for each store."""
    return {
        env["name"]: {key: set(env.get(key, [])) for key in KINDS}
        for env in entry.get("environments", [])
    }


def environment_findings(
    slug: str, entry: Mapping[str, Any], forbidden: AbstractSet[str], read: Reader | None = None
) -> list[Finding]:
    """Every finding for one repository's environment stores, read by name only.

    `forbidden` is the set spec/secret_names.py's resolve_secret_stores gives the repository stores.
    The reader is spec/resolve_secrets.py's read_names, the repository stores' own, on the host it pins.
    It is looked up at call time rather than bound as a default, so a test replacing it is the one read.
    """
    return compare(
        declared_stores(entry), held(slug, read or resolve_secrets.read_names), forbidden
    )


def check_secrets_names(run: Any) -> list[Finding]:
    """The registered secrets.names check: secret names per store, never values, against what the applicable mechanisms require and forbid."""
    stores = resolve_secrets.read_live_names(run.slug)
    required, forbidden = secret_names.resolve_secret_stores(
        run.spec["secrets"], run.entry, run.tree, run.read_project
    )
    return [f for f in secret_names.compare_stores(required, forbidden, stores) if f[0] != "OK"]


def check_secrets_environments(run: Any) -> list[Finding]:
    """The registered secrets.environments check, with the forbidden set the repository stores resolve to."""
    stores = secret_names.resolve_secret_stores(
        run.spec["secrets"], run.entry, run.tree, run.read_project
    )
    return environment_findings(run.slug, run.entry, stores[1])
