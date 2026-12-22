"""Read one named step out of a workflow or composite action, bounded to that step, and run it.

The readers work by indentation. A step is sliced out before any key is looked for in it. A step missing a key therefore reads as missing
rather than as the next step's key.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from subprocess import run

from host_capability import bash_or_skip


def step_script_text(text: str, name: str) -> str:
    """The `run` block of the step called `name` in `text`, dedented as a runner reads it.

    The `run:` key is looked for only at the step's own key level. A step without one therefore fails
    here rather than reading the next step's script.
    """
    step = yaml_step(text, name)
    key_level = len(step) - len(step.lstrip())
    match = re.search(rf"(?m)^ {{{key_level}}}run: \|[-+]?\n", step)
    if match is None:
        raise AssertionError(f"no run block in the step named {name!r}")
    indent = " " * (key_level + 2)
    script_lines = []
    for line in step[match.end() :].splitlines():
        if line.startswith(indent):
            script_lines.append(line.removeprefix(indent))
        elif not line:
            script_lines.append(line)
        else:
            break
    return "\n".join(script_lines)


def step_script(path: Path, name: str) -> str:
    """The `run` block of the step called `name` in the workflow or action at `path`."""
    return step_script_text(path.read_text(encoding="utf-8"), name)


def run_step_script(
    script: str,
    workspace: Path,
    env: dict[str, str],
    timeout: int = 60,
    *,
    scratch: Path | None = None,
    base: Mapping[str, str] | None = None,
) -> tuple[int, str, str, str]:
    """Run a step's `script` in `workspace`, with `env` added, for at most `timeout` seconds.

    The step file and GITHUB_OUTPUT sit in `scratch`, defaulting to `workspace`. The environment
    starts from `base`, defaulting to the process environment. Returns the exit status, the step's
    stdout where its workflow commands go, its stderr, and the text it wrote to GITHUB_OUTPUT.
    """
    where = workspace if scratch is None else scratch
    output = where / "github-output"
    output.write_text("", encoding="utf-8")
    # A file rather than bash -c, since Git Bash collapses the script's doubled backslashes in a -c argument.
    step = where / "step.sh"
    step.write_text(script, encoding="utf-8", newline="\n")
    result = run(
        [bash_or_skip(), str(step)],
        cwd=workspace,
        env={**(os.environ if base is None else base), "GITHUB_OUTPUT": str(output), **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=timeout,
    )
    return result.returncode, result.stdout, result.stderr, output.read_text(encoding="utf-8")


def yaml_step(text: str, name: str) -> str:
    """The one sequence item named `name`, its dash blanked so its keys read as a mapping.

    Read by indentation. The item ends at the first line at or left of its dash, so a key under
    a sibling step is never this step's.
    """
    lines = text.splitlines()
    starts = [
        i for i, line in enumerate(lines) if re.fullmatch(rf"( *)- name: {re.escape(name)}", line)
    ]
    if len(starts) != 1:
        raise AssertionError(f"{len(starts)} steps named {name!r}")
    first = lines[starts[0]]
    dash = len(first) - len(first.lstrip())
    item = [first[:dash] + "  " + first[dash + 2 :]]
    for line in lines[starts[0] + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= dash:
            break
        item.append(line)
    return "\n".join(item)


def yaml_value(text: str, *keys: str) -> str | None:
    """The text after the last key's colon at the nested mapping path `keys`, or None where absent.

    The text is raw rather than a parsed value, so quotes and a trailing comment are kept.

    Each key is looked for only among its parent's direct children, the shallowest lines under it.
    A comment line is no key at all. A commented-out or relocated entry therefore reads as absent.
    """
    lines = [
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    value = None
    for key in keys:
        if not lines:
            return None
        level = min(len(line) - len(line.lstrip()) for line in lines)
        found = None
        for i, line in enumerate(lines):
            if len(line) - len(line.lstrip()) == level and line[level:].startswith(f"{key}:"):
                found = i
                break
        if found is None:
            return None
        value = lines[found][level + len(key) + 1 :].strip()
        children = []
        for line in lines[found + 1 :]:
            if len(line) - len(line.lstrip()) <= level:
                break
            children.append(line)
        lines = children
    return value


def job_texts(workflow: str) -> dict[str, str]:
    """Each job's source text keyed by job id, cut by indentation so comments and step order stay as written."""
    lines = workflow.splitlines()
    start = next(i for i, line in enumerate(lines) if re.fullmatch(r"jobs:\s*(#.*)?", line))
    jobs: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines[start + 1 :]:
        header = re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*(#.*)?", line)
        if header:
            current = jobs.setdefault(header.group(1), [])
        elif line.strip() and not line.startswith(" "):
            break
        if current is not None:
            current.append(line)
    return {job: "\n".join(body) for job, body in jobs.items()}
