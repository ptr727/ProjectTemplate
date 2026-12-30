"""The Python lines a default-leaf PyPI caller tests under against those it consumes its package under, per WORKFLOW.md D1.8.

Each caller is read on its own, its validate job against each of its build-release-task.yml calls with PyPI on.
A call counts only where the job's own `uses:` reaches the hub task.
A carried local copy elsewhere, or another owner's copy, is not read.
An empty or absent input selects the root .python-version line, so it equals a one-line list naming that line.
"""

import json
from collections.abc import Callable
from typing import Any

CALLERS = (
    ".github/workflows/test-pull-request.yml",
    ".github/workflows/publish-release.yml",
)
HOOK = ".github/actions/build-pypi/action.yml"
VALIDATE = "validate-task.yml"
BUILD = "build-release-task.yml"
STRUCTURED = "a mapping or a sequence"

Finding = tuple[str, str]
Fidelity = Callable[[Any, str], tuple[Any, str]]
JobNodes = Callable[[str], dict[str, Any]]
HubTasks = Callable[[Any, str, bool], set[str]]
Children = Callable[[Any], dict[str, Any]]
Plain = Callable[[Any], Any]
ScalarText = Callable[[Any], str | None]
Helpers = tuple[JobNodes, HubTasks, Children, Plain, ScalarText]


def root_line(text: str | None) -> str | None:
    """The root .python-version line, its first line neither blank nor a comment, or None."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return None


def lines_of(value: str | None, root: str | None) -> frozenset[str] | str:
    """The set of lines an input's text selects, or that text where it is not a JSON array of strings."""
    text = (value or "").strip()
    if not text:
        return frozenset() if root is None else frozenset({root})
    try:
        parsed: object = json.loads(text)
    except ValueError:
        return text
    if not isinstance(parsed, list) or not all(isinstance(v, str) for v in parsed):
        return text
    return frozenset(v.strip() for v in parsed)


def _calls(
    text: str, task: str, helpers: Helpers, hub: str, is_hub: bool
) -> dict[str, dict[Any, str]]:
    """`{job key: {input: text}}` for each job calling the hub's `task`, read through spec/audit.py's own YAML helpers."""
    job_nodes, job_hub_tasks, mapping, plain, scalar_text = helpers
    out: dict[str, dict[Any, str]] = {}
    for key, job in job_nodes(text).items():
        if task in job_hub_tasks(job, hub, is_hub):
            node = mapping(job).get("with")
            inputs: object = None if node is None else plain(node)
            inputs = inputs if isinstance(inputs, dict) else {}
            texts = {k: scalar_text(v) for k, v in inputs.items()}
            out[key] = {k: STRUCTURED if v is None else v for k, v in texts.items()}
    return out


def _pypi_on(inputs: dict[Any, str]) -> bool:
    """Whether a build call leaves PyPI on, the task's default, where its input is not literal false."""
    return inputs.get("enable_pypi", "true").strip().lower() != "false"


def _shown(lines: frozenset[str] | str) -> list[str] | str:
    return sorted(lines) if isinstance(lines, frozenset) else repr(lines)


def findings(
    path: str, text: str, root: str | None, helpers: Helpers, hub: str, is_hub: bool
) -> list[Finding]:
    """DRIFT for each PyPI build call in `text` whose python-versions lines differ from its validate job's.

    `hub` and `is_hub` say which calls reach a hub task, per spec/audit.py's job_hub_tasks.
    """
    if path not in CALLERS:
        return []
    validate = _calls(text, VALIDATE, helpers, hub, is_hub).get("validate")
    builds = {k: v for k, v in _calls(text, BUILD, helpers, hub, is_hub).items() if _pypi_on(v)}
    if validate is None or not builds:
        return []
    tested = lines_of(validate.get("python-versions"), root)
    out: list[Finding] = []
    for key, inputs in sorted(builds.items()):
        consumed = lines_of(inputs.get("python-versions"), root)
        if consumed != tested:
            out.append(
                (
                    "DRIFT",
                    (
                        f"python-versions: {path} job {key} consumes the package under {_shown(consumed)}, "
                        f"and job validate tests under {_shown(tested)} (WORKFLOW.md D1.8)"
                    ),
                )
            )
    return out


def check(
    run: Any,
    path: str,
    _fidelity: Fidelity,
    hub_slug: Callable[[Any], str],
    job_nodes: JobNodes,
    job_hub_tasks: HubTasks,
    _mapping: Children,
    _plain: Plain,
    _scalar_text: ScalarText,
) -> list[Finding]:
    """The registered check, on a caller read at interface fidelity in a repo with no build-pypi hook of its own.

    spec/audit.py passes in its fidelity reader, its hub slug, and its YAML helpers. Imported here, it would be a second copy when it runs
    as a script, holding none of that run's state or patches.
    """
    text: str | None = run.content.get(path)
    if text is None or path not in CALLERS or run.tree is None or HOOK in run.tree:
        return []
    if _fidelity(run, path)[1] != "interface":
        return []
    helpers = (job_nodes, job_hub_tasks, _mapping, _plain, _scalar_text)
    root: str | None = run.read_text(".python-version") if ".python-version" in run.tree else None
    return findings(path, text, root_line(root), helpers, hub_slug(run), run.hub)
