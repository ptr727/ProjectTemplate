"""An interface unit's contract tokens, each read against the file's code view or one job's.

`artifactNameToken` and `requireTokens` read the whole file, so a token a stub owes outside every
job is checked too. A job name can satisfy such a token. Every token reads its view with a
leading newline, so a token anchored on one matches the first key too. In each view a key holding
nothing, an empty mapping or a bare block scalar key, reads `key: {}`. So a newline then
`permissions: {}` requires an empty workflow-level block, which neither a job-level block nor a
granted scope matches. `requireEventTypes` reads each event's `types:` list alone. A job name or a
branch filter then stands in for no subscription. `requireTokensInJob` and `forbidTokensInJob`
read one job each. The merge-bot stub's `on:` types must name `auto_merge_disabled`, or the hub
task's re-arm job never runs there and a disabled auto-merge stalls the pull request.

A `requireTokensInJob` token ending `-task.yml` names the hub task that job calls. Only that job's
own `uses:` reaching the hub's copy meets it, never the name appearing in the job's text. So a
local or another owner's copy is DRIFT even beside a hub call in another job. Where no job's
`uses:` calls it, the repository has not adopted that task yet, which is PENDING rather than DRIFT.
The job's own key and tokens then go unreported, because a renamed job adopts nothing. Nor do the
file's event types, which describe the hub task and bind only a file calling it.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

WORKFLOW_DIR = ".github/workflows"

PENDING_NOTE = (
    "A hub task the contract names and no job calls yet. The hub's docs/reusable-workflows.md "
    '"Rollout" stages each adoption, and a renamed job does not clear it.'
)


def _shown(token: str) -> str:
    """A token as a finding prints it, a newline written `\\n` so the finding stays one line."""
    return token.replace("\n", "\\n")


def _marked_view(view: str) -> str:
    """A code view as the tokens read it, an empty-valued key marked `key: {}`.

    A code view writes an empty mapping as a bare `key:` line, the same as a key with children
    under it. Here a bare key whose next line is no deeper reads `key: {}` instead.
    """
    lines = view.split("\n")
    depths = [len(line) - len(line.lstrip(" ")) for line in lines] + [-1]
    marked = [
        f"{line} {{}}"
        if line.endswith(":") and ": " not in line.strip() and depths[i + 1] <= depths[i]
        else line
        for i, line in enumerate(lines)
    ]
    return "\n" + "\n".join(marked)


def workflow_target(uses: str, repo: str) -> str | None:
    """What follows `<repo>/.github/workflows/` in a `uses:` value, or None for a call reaching elsewhere.

    `repo` is `<owner>/<repo>`, matched without regard to case as GitHub matches it, or `.`.
    """
    root = f"{repo}/{WORKFLOW_DIR}/".casefold()
    return uses[len(root) :] if uses.casefold().startswith(root) else None


def hub_tasks(calls: Sequence[str], hub: str, is_hub: bool) -> set[str]:
    """The hub workflows the `uses:` values in `calls` reach, each by its file name.

    A call reaches the task under `hub`'s workflows, `<owner>/<repo>` matched without regard to
    case, and in the hub itself under `./`. A carried local copy elsewhere is not the hub task.
    """
    repos = [hub] + (["."] if is_hub else [])
    return {
        target.split("@")[0]
        for uses in calls
        for repo in repos
        if (target := workflow_target(uses, repo)) is not None
    }


def pending_adoption(contract: Mapping[str, Any], called: set[str]) -> dict[str, str]:
    """Each contract job mapped to its hub task, where `called`, the hub tasks any job reaches per hub_tasks, lacks it."""
    return {
        job: tok
        for job, toks in contract.get("requireTokensInJob", {}).items()
        for tok in toks
        if tok.endswith("-task.yml") and tok not in called
    }


def token_findings(
    path: str,
    contract: Mapping[str, Any],
    file_view: str,
    job_views: Mapping[str, str],
    pending: Mapping[str, str],
    job_tasks: Mapping[str, set[str]],
    event_types: Sequence[str] = (),
) -> list[tuple[str, str]]:
    """PENDING for each job whose hub task no job calls, DRIFT for each other job or token the code lacks or forbids.

    `file_view` is the whole file's code view, and `job_views` each job's own, keyed by job.
    `pending` is pending_adoption's map, `job_tasks` each job's own hub_tasks, and `event_types`
    the values of each event's `types:` list. A job absent from `job_views` is already a
    requiredJobKeys or PENDING finding, so its tokens are not reported.
    """
    findings: list[tuple[str, str]] = [
        (
            "PENDING",
            f"interface: {path} job '{job}' is pending adoption: no job calls the hub's copy of '{task}', and renaming a job does not adopt it",
        )
        for job, task in pending.items()
    ]
    findings += [
        ("DRIFT", f"interface: {path} missing required job '{job}'")
        for job in contract.get("requiredJobKeys", [])
        if job not in job_views and job not in pending
    ]
    marked_file = _marked_view(file_view)
    marked_jobs = {job: _marked_view(view) for job, view in job_views.items()}
    tok = contract.get("artifactNameToken")
    if tok and tok not in marked_file:
        findings.append(
            ("DRIFT", f"interface: {path} missing the '{tok}<branch>-<target>' artifact handoff")
        )
    findings += [
        ("DRIFT", f"interface: {path} missing required '{_shown(t)}'")
        for t in contract.get("requireTokens", [])
        if t not in marked_file
    ]
    findings += [
        ("DRIFT", f"interface: {path} 'on:' missing required event type '{t}'")
        for t in contract.get("requireEventTypes", [])
        if t not in event_types and not pending
    ]
    for job, toks in contract.get("requireTokensInJob", {}).items():
        if job in job_views and job not in pending:
            findings += [
                ("DRIFT", f"interface: {path} job '{job}' does not call the hub's copy of '{t}'")
                for t in toks
                if t.endswith("-task.yml") and t not in job_tasks[job]
            ]
            findings += [
                ("DRIFT", f"interface: {path} job '{job}' missing required '{_shown(t)}'")
                for t in toks
                if not t.endswith("-task.yml") and t not in marked_jobs[job]
            ]
    for job, toks in contract.get("forbidTokensInJob", {}).items():
        if job in job_views and job not in pending:
            findings += [
                ("DRIFT", f"interface: {path} job '{job}' uses forbidden '{_shown(t)}'")
                for t in toks
                if t in marked_jobs[job]
            ]
    return findings


def workflow_findings(
    path: str,
    contract: Mapping[str, Any],
    root: Any,
    helpers: tuple[
        Callable[..., str],
        Callable[[Any], dict[str, Any]],
        Callable[[Any], list[Any]],
        Callable[[Any, str, bool], set[str]],
    ],
    hub: str,
    is_hub: bool,
) -> list[tuple[str, str]]:
    """token_findings over a composed workflow, read with spec/audit.py's code_view, _mapping, _plain_list, and job_hub_tasks.

    `hub` and `is_hub` say which calls reach a hub task, per job_hub_tasks.
    """
    code_view, mapping, plain_list, job_hub_tasks = helpers
    jobs = mapping(mapping(root).get("jobs"))
    job_views = {job: f"  {job}:\n{code_view(node, 2)}" for job, node in jobs.items()}
    job_tasks = {job: job_hub_tasks(node, hub, is_hub) for job, node in jobs.items()}
    event_types = [
        str(t)
        for event in mapping(mapping(root).get("on")).values()
        for t in plain_list(mapping(event).get("types"))
    ]
    pending = pending_adoption(contract, set().union(*job_tasks.values()))
    return token_findings(
        path, contract, code_view(root), job_views, pending, job_tasks, event_types
    )
