"""A publisher's triggers and header line, each read against the registry's releaseTrigger, per WORKFLOW.md "Release Model".

A model is told apart by the `on:` keys its publisher declares and by whether a `push` carries `paths:`.
Two models share a dispatch and a schedule, and there the publish jobs' dispatch gate decides, since only one of them publishes on that schedule.
The header is the file's first comment line, which names the model so a reader need not decode the triggers.
"""

import re

PUBLISHER = ".github/workflows/publish-release.yml"
HEADER = re.compile(r"# Publishing model: ([a-z-]+)\.")

# Each model's required and forbidden `on:` keys, and whether a schedule it carries publishes, None where that is not judged.
MODELS = {
    "dispatch-only": ({"workflow_dispatch"}, {"push"}, False),
    "scheduled": ({"workflow_dispatch", "schedule"}, {"push"}, True),
    "scheduled-upstream-pin": ({"workflow_dispatch", "schedule", "push"}, set(), None),
    "bot-push": ({"workflow_dispatch", "push"}, {"schedule"}, None),
}


def header_model(text):
    """The model the first comment line names, or None where that line names none."""
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            match = HEADER.match(line.strip())
            return match.group(1) if match else None
    return None


def findings(path, text, model, helpers):
    """DRIFT for each way the publisher `text` disagrees with the declared `model`."""
    compose, mapping, plain, workflow_events, schedule_never_publishes = helpers
    root = compose(text)
    doc = None if root is None else plain(root)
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
    if "push" in events and "paths" not in mapping(push):
        out.append(("DRIFT", f"{where} its push carries no paths: filter of the shipped inputs"))
    # A push already reads as forbidden, and it alone makes every schedule read as publishing.
    scheduled = "schedule" in events and "push" not in events and schedule_publishes is not None
    if scheduled and schedule_never_publishes(doc) == schedule_publishes:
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


def check(run, path, fidelity, helpers):
    """The registered check, on the publisher read at interface fidelity in a repo declaring a known model."""
    text = run.content.get(path)
    model = run.entry.get("releaseTrigger")
    if fidelity != "interface" or text is None or path != PUBLISHER or model not in MODELS:
        return []
    return findings(path, text, model, helpers)
