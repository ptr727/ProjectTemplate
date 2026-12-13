"""The Python lines a default-leaf PyPI caller tests under against those it consumes its package under, per WORKFLOW.md D1.8.

Each caller is read on its own, its validate job against each of its build-release-task.yml calls with PyPI on.
An empty or absent input selects the root .python-version line, so it equals a one-line list naming that line.
"""

import json

import yaml

CALLERS = (
    ".github/workflows/test-pull-request.yml",
    ".github/workflows/publish-release.yml",
)
HOOK = ".github/actions/build-pypi/action.yml"
VALIDATE = "validate-task.yml"
BUILD = "build-release-task.yml"


def root_line(text):
    """The root .python-version line, its first line neither blank nor a comment, or None."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return None


def lines_of(value, root):
    """The set of lines an input selects, or its raw text where it is not a JSON array of strings."""
    text = "" if value is None else str(value).strip()
    if not text:
        return frozenset() if root is None else frozenset({root})
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    if not isinstance(parsed, list) or not all(isinstance(v, str) for v in parsed):
        return text
    return frozenset(v.strip() for v in parsed)


def _calls(jobs, task):
    """`{job key: with mapping}` for each job whose `uses:` names `task`."""
    out = {}
    for key, job in jobs.items():
        if isinstance(job, dict) and task in str(job.get("uses", "")):
            out[key] = job.get("with") if isinstance(job.get("with"), dict) else {}
    return out


def _pypi_on(inputs):
    """Whether a build call leaves PyPI on, the task's default, where its input is not literal false."""
    return str(inputs.get("enable_pypi", True)).strip().lower() != "false"


def _shown(lines):
    return sorted(lines) if isinstance(lines, frozenset) else repr(lines)


def findings(path, text, root):
    """DRIFT for each PyPI build call in `text` whose python-versions lines differ from its validate call's."""
    if path not in CALLERS:
        return []
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return []
    validate = _calls(jobs, VALIDATE).get("validate")
    builds = {k: v for k, v in _calls(jobs, BUILD).items() if _pypi_on(v)}
    if validate is None or not builds:
        return []
    tested = lines_of(validate.get("python-versions"), root)
    out = []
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


def check_interface_python_versions(run, path):
    """The registered check, on a caller read at interface fidelity in a repo with no build-pypi hook of its own."""
    item = run.baseline[path][0]
    text = run.content.get(path)
    if (item or {}).get("fidelity") != "interface" or text is None or path not in CALLERS:
        return []
    if run.tree is None or HOOK in run.tree:
        return []
    root = run.read_text(".python-version") if ".python-version" in run.tree else None
    return findings(path, text, root_line(root))
