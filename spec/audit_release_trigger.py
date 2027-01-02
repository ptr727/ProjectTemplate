"""A publisher's triggers and header line, each read against the registry's releaseTrigger, per WORKFLOW.md "Release Model".

A model is told apart by the `on:` keys its publisher declares, and a `push` must name `main` alone and list its `paths:`.
A schedule publishes or only retests by the publish jobs' dispatch gate, judged as if no `push` were declared.
The header is the file's first comment line, which names the model so a reader need not decode the triggers.
"""

import re
from collections.abc import Callable
from typing import Any

Finding = tuple[str, str]
Compose = Callable[[str], Any]
Children = Callable[[Any], dict[str, Any]]
Plain = Callable[[Any], Any]
Events = Callable[[Any], set[str]]
NeverPublishes = Callable[[dict[Any, Any]], bool]
Helpers = tuple[Compose, Children, Plain, Events, NeverPublishes]

PUBLISHER = ".github/workflows/publish-release.yml"
HEADER = re.compile(r"# Publishing model: ([a-z-]+)\.")

# Each model's required and forbidden `on:` keys, and whether a schedule it carries publishes, None where it carries none.
MODELS: dict[str, tuple[set[str], set[str], bool | None]] = {
    "dispatch-only": ({"workflow_dispatch"}, {"push"}, False),
    "scheduled": ({"workflow_dispatch", "schedule"}, {"push"}, True),
    "scheduled-upstream-pin": ({"workflow_dispatch", "schedule", "push"}, set(), True),
    "bot-push": ({"workflow_dispatch", "push"}, {"schedule"}, None),
}


def header_model(text: str) -> str | None:
    """The model the first comment line names, or None where that line names none."""
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            match = HEADER.match(line.strip())
            return match.group(1) if match else None
    return None


def pin_only(paths: list[Any]) -> bool:
    """Whether `paths` names one file and no pattern, the shape of a push naming only the upstream pin.

    Which file is the pin is the repository's own, so a single literal path naming another file passes.
    """
    return len(paths) == 1 and isinstance(paths[0], str) and not re.search(r"[*?\[\]!]", paths[0])


def findings(path: str, text: str, model: str, helpers: Helpers) -> list[Finding]:
    """DRIFT for each way the publisher `text` disagrees with the declared `model`."""
    compose, mapping, plain, workflow_events, schedule_never_publishes = helpers
    root: object = compose(text)
    doc: object = None if root is None else plain(root)
    if not isinstance(doc, dict):
        return []
    needs, forbids, schedule_publishes = MODELS[model]
    events = workflow_events(doc)
    where = f"release-trigger: {path} declares releaseTrigger {model}, but"
    out = [
        ("DRIFT", f'{where} its on: lacks {event} (WORKFLOW.md "Release Model")')
        for event in sorted(needs - events)
    ]
    out += [
        ("DRIFT", f'{where} its on: carries {event} (WORKFLOW.md "Release Model")')
        for event in sorted(forbids & events)
    ]
    push = mapping(mapping(root).get("on")).get("push")
    declared: object = plain(push) if push is not None else None
    push_filter = declared if isinstance(declared, dict) else {}
    if "push" in events and push_filter.get("branches") != ["main"]:
        out.append(("DRIFT", f"{where} its push names branches other than [main]"))
    paths: Any = push_filter.get("paths")
    if "push" in events and not (isinstance(paths, list) and paths):
        out.append(("DRIFT", f"{where} its push carries no paths: filter of the shipped inputs"))
    elif "push" in events and model == "scheduled-upstream-pin" and not pin_only(paths):
        out.append(("DRIFT", f"{where} its push paths: name more than the one upstream pin file"))
    # A push makes every schedule read as publishing, so the gate is read with it set aside.
    without_push = {"on": {event: None for event in events - {"push"}}, "jobs": doc.get("jobs")}
    scheduled = "schedule" in events and schedule_publishes is not None
    if scheduled and schedule_never_publishes(without_push) == schedule_publishes:
        gate = "carries" if schedule_publishes else "lacks"
        out.append(
            (
                "DRIFT",
                f"{where} a build-release-task.yml job {gate} the github.event_name == 'workflow_dispatch' gate (WORKFLOW.md D4.1)",
            )
        )
    named = header_model(text)
    if named != model:
        shown = "no model" if named is None else named
        out.append(
            (
                "DRIFT",
                f"{where} its first comment line names {shown}, expected '# Publishing model: {model}.'",
            )
        )
    return out


def check(
    run: Any,
    path: str,
    _fidelity: Callable[[Any, str], tuple[Any, str]],
    _compose: Compose,
    _mapping: Children,
    _plain: Plain,
    workflow_events: Events,
    _schedule_never_publishes: NeverPublishes,
) -> list[Finding]:
    """The registered check, on the publisher read at interface fidelity in a repo declaring a known model.

    spec/audit.py passes in its fidelity reader and its YAML helpers. Imported here, it would be a second copy when it runs
    as a script, holding none of that run's state or patches.
    """
    text: str | None = run.content.get(path)
    model: str | None = run.entry.get("releaseTrigger")
    if text is None or path != PUBLISHER or model not in MODELS:
        return []
    if _fidelity(run, path)[1] != "interface":
        return []
    helpers = (_compose, _mapping, _plain, workflow_events, _schedule_never_publishes)
    return findings(path, text, model, helpers)
