#!/usr/bin/env python3
"""Protect release and audit boundaries from fail-open regressions."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from subprocess import run
from typing import Any, NamedTuple

import no_live_gh  # noqa: F401
from host_capability import bash_or_skip
from runner_commands import forged_lines
from sdk_baseline import baseline_line
from workflow_steps import (
    job_texts,
    run_step_script,
    step_script,
    step_script_text,
    yaml_step,
    yaml_value,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spec"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import docker_lint
from git_env import git_location_cleared, without_git_location

REPO = Path(__file__).resolve().parents[1]


SHELL_LABELS = ("bash", "sh", "shell")

HUB_PIN = re.compile(r"(ptr727/ProjectTemplate/\.github/workflows/[\w-]+\.yml)@(\S+(?: # \S+)?)")


def documented(snippet: str) -> str:
    """Return `snippet` as docs/reusable-workflows.md quotes it, each hub pin replaced by the placeholder an adopter resolves."""
    return HUB_PIN.sub(r"\1@<hub-main-commit-sha> # <release-tag>", snippet)


class FencedBlock(NamedTuple):
    """One fenced code block: the 1-based line its opener sits on, its label, and its body."""

    line: int
    label: str
    body: str


FENCE_RUN = re.compile(r"`{3,}|~{3,}")
FENCE_LINE = re.compile(r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})(?P<info>[^`~]*)$")


def fenced_blocks(markdown: str) -> list[FencedBlock]:
    """Every fenced code block in `markdown`, dedented by its own opener's indent.

    The label is filtered by the caller rather than by the scan, because a scanner that skips an
    unwanted opener walks into its body. A block illustrating Markdown would then hand out the
    blocks it contains.

    A line carrying a fence run is refused unless it matches `FENCE_LINE`. That is up to three
    spaces, the run, and an info string carrying no backtick or tilde. Legal Markdown is among
    what this refuses. Widening it is a deliberate edit here.

    A fence line met while a block is open either closes the block or raises. A labelled opener
    there always raises on its info string, so no labelled block is read as another's body.

    Only a space or a tab may follow a closing fence, and only a space carries a body's indent.
    """
    blocks: list[FencedBlock] = []
    # A renderer ends a line on a newline, and on a carriage return alone or paired.
    # `str.splitlines` also breaks on separators a renderer keeps as text.
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    opener: re.Match[str] | None = None
    opened_at = 0
    body: list[str] = []
    for number, line in enumerate(lines, start=1):
        fence = FENCE_LINE.match(line)
        if FENCE_RUN.search(line) and not fence:
            raise AssertionError(f"line {number} carries a fence run that is not a fence line")
        if not fence:
            if opener is not None:
                body.append(line)
            continue
        if opener is None:
            opener, opened_at, body = fence, number, []
            continue
        open_fence = opener.group("fence")
        close = fence.group("fence")
        if (
            close[0] != open_fence[0]
            or len(close) < len(open_fence)
            or fence.group("info").strip(" \t")
        ):
            raise AssertionError(
                f"line {number} does not close the block opened at line {opened_at}"
            )
        indent = len(opener.group("indent"))
        # A body line not simply carrying the indent in spaces is refused rather than guessed at.
        # A blank line here is one of spaces alone.
        for offset, line in enumerate(body):
            if line.strip(" ") and line[:indent] != " " * indent:
                raise AssertionError(
                    f"line {opened_at + 1 + offset} is indented less than the block's opener"
                )
        words = opener.group("info").split()  # any-whitespace: no matched label holds whitespace
        blocks.append(
            FencedBlock(
                opened_at,
                words[0] if words else "",
                "\n".join(line[indent:] for line in body),
            )
        )
        opener = None
    if opener is not None:
        raise AssertionError(f"unterminated block opened at line {opened_at}")
    return blocks


# A call whose argument does not open with a quote is taken as unnamed, which over-reaches.
# A string literal opening the argument list names the characters.
# It does so written positionally or by keyword.
# A byte, raw or unicode prefix leaves the characters written out.
# Two of those is every combination the grammar defines.
# An f-string or a t-string is not admitted, since what it interpolates is not written here.
# Whitespace before it is stepped over inside the lookahead, where it cannot reach the quote.
# Whitespace before the parenthesis is not stepped over.
# The scanned functions' comments are read too, so a sentence naming a method would read as one.
# What that misses is a call spaced before its parenthesis or after its dot.
# CI runs `ruff format --check`, and a clone with the hooks path set fails the commit.
# So neither spelling reaches a review.
# A named constant passed by name reads the same here as no argument at all.
# The conservative direction is the right one.
# Its cost is a comment, where the alternative is the class of defect this exists to stop.
BARE_PREDICATE = re.compile(
    r"\.(strip|lstrip|rstrip|split|rsplit|splitlines|isspace)"
    r"\((?![ \t]*(?:\w+[ \t]*=[ \t]*)?[bBrRuU]{0,2}[\"'])"
)
# A wide class written into a pattern does the same as a bare call.
# `re.UNICODE` is the default for a `str` pattern.
# Only the `\s` spelling is reached, not `\S` or a set built from either.
WIDE_CLASS = re.compile(r"\\s")


def bare_whitespace_predicates(source: str) -> tuple[list[str], int]:
    """Unmarked lines of `source` taking Python's whitespace class, and the count of marked ones.

    The count is of predicates rather than lines, since two on one line are two decisions.
    """
    offenders: list[str] = []
    exempt = 0
    for line in source.split("\n"):
        hits = len(BARE_PREDICATE.findall(line)) + len(WIDE_CLASS.findall(line))
        if not hits:
            continue
        if "any-whitespace:" in line:
            exempt += hits
            continue
        offenders.append(line.strip())  # any-whitespace: a report of a line, not a parse of one
    return offenders, exempt


BASH_ONLY = ("<(", "<<<", "$'", "[[")


def mislabeled_posix_blocks(markdown: str) -> list[tuple[int, str]]:
    """Blocks labelled as POSIX shell whose body needs bash, as (line, label) pairs."""
    return [
        (block.line, block.label)
        for block in fenced_blocks(markdown)
        if block.label.lower() in {"sh", "shell"}
        and any(token in block.body for token in BASH_ONLY)
    ]


def shell_blocks(markdown: str) -> list[str]:
    """The body of every fenced block in `markdown` whose label names a shell."""
    return [b.body for b in fenced_blocks(markdown) if b.label.lower() in SHELL_LABELS]


def yaml_blocks(markdown: str) -> list[str]:
    """The body of every fenced YAML block in `markdown`, ending in the newline a file holding it ends in."""
    return [b.body + "\n" for b in fenced_blocks(markdown) if b.label.lower() == "yaml"]


def fenced_shell_block(markdown: str, marker: str) -> str:
    """The one fenced shell block in `markdown` containing `marker`.

    Anchoring on what a block is about rather than on a variable name inside it keeps this
    finding the block. It keeps finding the block after the block is rewritten, which is how a
    rename silently stopped the probe below from being exercised at all.
    """
    blocks = [block for block in shell_blocks(markdown) if marker in block]
    if len(blocks) != 1:
        raise AssertionError(f"expected one shell block mentioning {marker!r}, found {len(blocks)}")
    return blocks[0]


class ReleaseGuardCase(unittest.TestCase):
    """Publishing and audit discovery require their prerequisite checks to succeed."""

    def test_pypi_artifact_name_matches_contracts_and_consumers(self) -> None:
        canonical_name = "pypi-build-"
        legacy_name = "pypilibrary" + "-build-"
        required_paths = (
            "GOVERNANCE.md",
            "WORKFLOW.md",
            ".github/actions/pypi-build-default/action.yml",
            "docs/reusable-workflows.md",
        )

        for relative_path in required_paths:
            with self.subTest(path=relative_path):
                content = (REPO / relative_path).read_text(encoding="utf-8")
                self.assertIn(canonical_name, content)

        # The prefix loop above passes on the action's own directory name, so it fails open alone.
        # A producer typo leaves the publish job downloading nothing, and a loose delete filter blanket-deletes.
        producer = (REPO / ".github/actions/pypi-build-default/action.yml").read_text(
            encoding="utf-8"
        )
        consumer = (REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8")
        self.assertRegex(producer, r"(?m)^[ \t]*name: pypi-build-\$\{\{ inputs\.branch \}\}[ \t]*$")
        self.assertRegex(
            consumer, r"(?m)^[ \t]*name: pypi-build-\$\{\{ github\.ref_name \}\}[ \t]*$"
        )
        self.assertIn('select(.name == "pypi-build-" + env.GITHUB_REF_NAME)', consumer)

        tracked_text = run(
            ["git", "grep", "-n", legacy_name],
            cwd=REPO,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual("", tracked_text.stdout)
        self.assertEqual(1, tracked_text.returncode)

    def test_pypi_default_versions_from_the_semver2_core(self) -> None:
        """The hub PyPI default stamps SemVer2's M.N.P core rather than AssemblyFileVersion.

        For a two-part version.json base NBGV fills AssemblyFileVersion's fourth segment from the
        commit id, so a version built from it never equals the release tag. The four-part refusal
        case below is that shape.
        """
        action = (REPO / ".github/actions/pypi-build-default/action.yml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("assembly-file-version", action)

        marker = "    - name: Compute PyPI version step\n"
        self.assertIn(marker, action)
        script = step_script_text(action, "Compute PyPI version step")

        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)

            def compute(branch: str, semver2: str) -> tuple[int, str, str, str]:
                return run_step_script(script, scratch, {"BRANCH": branch, "SEMVER2": semver2})

            stamped = {
                ("main", "1.2.34"): "1.2.34",
                ("develop", "1.2.34-g1a2b3c4d5e"): "1.2.34.dev0",
                ("main", "1.2.34+build.7"): "1.2.34",
            }
            for (branch, semver2), expected in stamped.items():
                with self.subTest(branch=branch, semver2=semver2):
                    code, _, _, written = compute(branch, semver2)
                    self.assertEqual(0, code)
                    self.assertEqual(f"version={expected}\n", written)

            # An unset input would otherwise stamp an empty version, and four parts is the shape the defect stamped.
            for semver2 in ("", "1.2", "1.2.34.51234"):
                with self.subTest(semver2=semver2):
                    code, _, _, written = compute("main", semver2)
                    self.assertEqual(1, code)
                    self.assertEqual("", written)

            # The rejected value is printed for diagnosis, and neither command syntax may survive in it.
            # The runner reads a :: command only at a line start, but a ##[ command anywhere in a line.
            for injected in (
                "1.2\n::error::injected",
                "1.2\n##[error]injected",
                "1.2\n\u3000::warning::injected",
            ):
                with self.subTest(injected=injected):
                    code, stdout, _, _ = compute("main", injected)
                    self.assertEqual(1, code)
                    self.assertIn("injected", stdout)
                    self.assertEqual(
                        ["::error::semver2 carries no M.N.P core to build a PEP 440 version from."],
                        forged_lines(stdout),
                    )

            # The version step compares the branch but never prints it.
            code, stdout, stderr, written = compute(
                "x\n##[error]injected\n::error::injected", "1.2.34"
            )
            self.assertEqual(0, code)
            self.assertEqual("version=1.2.34\n", written)
            self.assertNotIn("injected", stdout + stderr)

        # Both hook steps receive SemVer2, the caller hook as the dotnet-publish and build-nuget hooks already do.
        workflow = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["build-pypi"]
        self.assertEqual(
            2, job.count("          semver2: ${{ needs.get-version.outputs.SemVer2 }}\n")
        )

    def test_release_the_token_cannot_tag_is_superseded(self) -> None:
        """github-release re-dispatches the publisher and cancels itself once the head's workflows differ, per D4.7.

        GITHUB_TOKEN's tag create answers 403 at a commit whose .github/workflows tree no longer
        matches its branch's head. The step therefore decides before the create step runs. It dispatches
        only where every push since was a release bot's. The stub proves that by running the step's own
        --jq filter against a constructed repository activity response.
        """
        workflow = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        marker = "      - name: Supersede a release the token cannot tag step\n"
        self.assertIn(marker, workflow)
        self.assertLess(
            workflow.index(marker), workflow.index("      - name: Create GitHub release step\n")
        )
        script = step_script_text(workflow, "Supersede a release the token cannot tag step")

        plan = (REPO / ".github/workflows/publish-plan-task.yml").read_text(encoding="utf-8")
        allowed: set[str] = set(re.findall(r'"\$ACTOR" == "([^"]+)"', plan))
        self.assertTrue(allowed)
        self.assertEqual(allowed, set(re.findall(r'"\$actor" == "([^"]+)"', script)))
        stub = (REPO / "catalog/snippets/workflows/publish-release.yml").read_text(encoding="utf-8")
        group = next(line for line in stub.splitlines() if line.startswith("  group:"))
        self.assertEqual(allowed, set(re.findall(r"github\.actor != '([^']+)'", group)))
        suffix: str = re.findall(r"\$\{\{(.*?)\}\}", group)[2]
        py = (
            suffix.replace("&&", " and ")
            .replace("||", " or ")
            .replace("format('-{0}', github.run_id)", "'-' + str(run_id)")
            .replace("github.event_name", "event")
            .replace("github.ref", "ref")
            .replace("github.actor", "actor")
        )

        def suffix_for(event: str, ref: str, actor: str) -> str:
            return str(eval(py, {}, {"event": event, "ref": ref, "actor": actor, "run_id": 7}))

        main = "refs/heads/main"
        self.assertEqual("", suffix_for("workflow_dispatch", "refs/heads/develop", "someone"))
        self.assertEqual("", suffix_for("schedule", main, "someone"))
        self.assertEqual("", suffix_for("push", main, "ptr727-codegen[bot]"))
        self.assertEqual("-7", suffix_for("push", main, "someone"))
        self.assertEqual("-7", suffix_for("push", "refs/heads/develop", "ptr727-codegen[bot]"))
        blocks = yaml_blocks((REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8"))
        stub_name = stub.splitlines()[0]
        self.assertIn(documented(stub), [block for block in blocks if block.startswith(stub_name)])

        bot = {"login": "ptr727-codegen[bot]"}
        middle = "e" * 40

        def one_push(built: str, head: str) -> list[dict[str, object]]:
            return [{"after": head, "before": built, "activity_type": "pr_merge", "actor": bot}]

        def publish(
            later_path: str,
            pushes: Callable[[str, str], list[dict[str, object]]] = one_push,
            push_during_check: bool = False,
        ) -> tuple[int, list[str]]:
            with tempfile.TemporaryDirectory() as scratch:
                root = Path(scratch)
                bin_dir = root / "bin"
                bin_dir.mkdir()
                activity = root / "activity.json"
                calls = root / "calls"
                work = root / "work"
                (bin_dir / "gh").write_text(
                    "#!/bin/sh\n"
                    'if [ "$1" = api ]; then\n'
                    f'  echo "api $2" >> "{calls}"\n'
                    '  if [ -n "$PUSH_DURING_CHECK" ]; then '
                    f'git -C "{work}" commit -q --allow-empty -m again && git -C "{work}" push -q origin main; fi\n'
                    f'  exec jq -r "$4" "{activity}"\n'
                    "fi\n"
                    f'echo "$*" >> "{calls}"\n',
                    encoding="utf-8",
                )
                (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                for stub in bin_dir.iterdir():
                    stub.chmod(0o755)
                env = {
                    **os.environ,
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "t",
                    "GIT_AUTHOR_EMAIL": "t@example.invalid",
                    "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@example.invalid",
                }

                def git(cwd: Path, *args: str) -> str:
                    return run(
                        ["git", *args],
                        cwd=cwd,
                        env=env,
                        check=True,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                    ).stdout.strip()

                origin = root / "origin.git"
                git(root, "init", "--bare", "-b", "main", str(origin))
                git(root, "clone", str(origin), str(work))
                git(work, "checkout", "-b", "main")
                for relative in (".github/workflows/ci.yml", "src/app.py"):
                    (work / relative).parent.mkdir(parents=True, exist_ok=True)
                    (work / relative).write_text("one\n", encoding="utf-8")
                git(work, "add", ".")
                git(work, "commit", "-m", "built")
                git(work, "push", "origin", "main")
                built_sha = git(work, "rev-parse", "HEAD")
                built = root / "built"
                git(root, "clone", str(origin), str(built))
                (work / later_path).write_text("two\n", encoding="utf-8")
                git(work, "commit", "-am", "later")
                git(work, "push", "origin", "main")
                head_sha = git(work, "rev-parse", "HEAD")
                activity.write_text(json.dumps(pushes(built_sha, head_sha)), encoding="utf-8")
                code, _, _, _ = run_step_script(
                    script,
                    built,
                    {
                        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                        "BRANCH": "main",
                        "GITHUB_REPOSITORY": "example/widget",
                        "GITHUB_RUN_ID": "42",
                        "GITHUB_WORKFLOW_REF": "example/widget/.github/workflows/publish-release.yml@refs/heads/main",
                        "PUSH_DURING_CHECK": "1" if push_during_check else "",
                    },
                    scratch=root,
                    base=env,
                )
                logged = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
                return code, logged

        query = "api repos/example/widget/activity?ref=refs/heads/main&per_page=100"
        dispatched = [
            query,
            "workflow run publish-release.yml --repo example/widget --ref main",
            "run cancel 42 --repo example/widget",
        ]
        self.assertEqual((0, []), publish("src/app.py"))
        self.assertEqual((1, dispatched), publish(".github/workflows/ci.yml"))

        def two_pushes(second: dict[str, str]) -> Callable[[str, str], list[dict[str, object]]]:
            return lambda built, head: [
                {"after": head, "before": middle, "activity_type": "push", "actor": bot},
                {"after": middle, "before": built, "activity_type": "pr_merge", "actor": second},
            ]

        self.assertEqual((1, dispatched), publish(".github/workflows/ci.yml", two_pushes(bot)))
        refusals: dict[str, dict[str, object]] = {
            "human pusher": {"pushes": two_pushes({"login": "maintainer"})},
            "no pusher": {
                "pushes": lambda built, head: [
                    {"after": head, "before": built, "activity_type": "push", "actor": None}
                ]
            },
            "force push": {
                "pushes": lambda built, head: [
                    {"after": head, "before": built, "activity_type": "force_push", "actor": bot}
                ]
            },
            "no record": {"pushes": lambda built, head: []},
            "cycle": {
                "pushes": lambda built, head: [
                    {"after": head, "before": middle, "activity_type": "push", "actor": bot},
                    {"after": middle, "before": head, "activity_type": "push", "actor": bot},
                ]
            },
            "push during check": {"push_during_check": True},
        }
        for name, case in refusals.items():
            with self.subTest(name):
                self.assertEqual(
                    (1, [query]),
                    publish(".github/workflows/ci.yml", **case),  # type: ignore[arg-type]
                )

    def test_release_gate_refuses_a_branch_git_would_not_name(self) -> None:
        """validate-release refuses a branch git would not accept as a name, on a smoke run too.

        Such a value can carry a newline and a :: command into any later step that prints the branch.
        It can equally carry a ##[ token, which the runner reads anywhere in a line, into such a step.
        The refusal never echoes it.
        """
        workflow = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        marker = "      - name: Validate branch and version consistency step\n"
        self.assertIn(marker, workflow)
        script = step_script_text(workflow, "Validate branch and version consistency step")

        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def gate(branch: str, semver2: str, smoke: str = "false") -> tuple[int, str]:
            env = {"BRANCH": branch, "SEMVER2": semver2, "SMOKE": smoke}
            code, stdout, stderr, _ = run_step_script(script, scratch, env)
            return code, stdout + stderr

        self.assertEqual(0, gate("develop", "1.2.34-g1a2b3c4d5e")[0])
        self.assertEqual(0, gate("feature/x-1", "1.2.34", smoke="true")[0])

        # A prerelease version, so only the branch check can refuse it.
        injected = "x\n##[error]injected\n::error::injected"
        for smoke in ("false", "true"):
            with self.subTest(smoke=smoke):
                code, output = gate(injected, "1.2.34-g1a2b3c4d5e", smoke=smoke)
                self.assertEqual(1, code)
                self.assertEqual(
                    [
                        "::error::The branch input is not a valid git branch name, so the build is refused."
                    ],
                    forged_lines(output),
                )
                self.assertNotIn("injected", output)

        # A valid branch reaches the version check, whose refusal names the version it rejected.
        code, output = gate("feature/x-1", "1.2.34")
        self.assertEqual(1, code)
        self.assertIn("'1.2.34'", output)

    def test_no_run_script_interpolates_a_ref_name(self) -> None:
        """No run: script interpolates an expression that `names_a_ref` flags.

        An expression is pasted into the script before bash parses it. Git accepts a branch
        named like x$(id). An interpolated name would therefore run as code in a job holding the token.
        """
        paths = [
            *sorted((REPO / ".github/workflows").glob("*.y*ml")),
            *sorted((REPO / ".github/actions").glob("*/action.y*ml")),
            *sorted((REPO / "catalog/snippets/workflows").glob("*.y*ml")),
            REPO / "docs/reusable-workflows.md",
        ]
        expression = re.compile(r"\$\{\{((?:(?!\}\}).)*)(?:\}\}|$)")
        bracket = re.compile(r"\[\s*(?:'([\w-]+)'|\d+|\*)\s*\]")
        ref_name = re.compile(
            r"\b(?:inputs\.branch|github\.(?:ref_name|head_ref|base_ref|ref)"
            r"|github\.event\.[\w.*]*(?:ref|branch))\b"
        )

        def names_a_ref(line: str) -> bool:
            bodies: list[str] = expression.findall(line)
            return any(ref_name.search(bracket.sub(r".\1", body)) for body in bodies)

        opener = re.compile(r"^( *)(- )?run:")
        blocks = 0
        offenders: list[str] = []
        for path in paths:
            block_indent: int | None = None
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                indent = len(line) - len(line.lstrip(" "))
                if block_indent is not None and line.strip() and indent <= block_indent:
                    block_indent = None
                match = opener.match(line)
                if match:
                    blocks += 1
                    block_indent = len(match.group(1)) + len(match.group(2) or "")
                if block_indent is not None and names_a_ref(line):
                    offenders.append(f"{path.relative_to(REPO)}:{number}")
        # A scanner that recognized no run: block would pass on any tree.
        self.assertGreater(blocks, 50)
        self.assertEqual([], offenders)
        for form in (
            "${{ github.event.pull_request.head.ref }}",
            "${{ github.event.workflow_run.head_branch }}",
            "${{ format('{0}', github.ref_name) }}",
            "${{ inputs['branch'] }}",
            "${{ github[ 'ref_name' ] }}",
            "${{ github.event['pull_request'].head['ref'] }}",
            "${{ github.event.workflow_run.pull_requests[0].head.ref }}",
            "${{ github.event.workflow_run.pull_requests.*.head.ref }}",
        ):
            with self.subTest(form=form):
                self.assertTrue(names_a_ref(form))
        for form in (
            "${{ github.event_name }} ${{ github.run_id }}",
            "${{ github['event_name'] }}",
        ):
            with self.subTest(form=form):
                self.assertFalse(names_a_ref(form))

    def test_default_leaves_upload_a_smoke_gated_release_asset(self) -> None:
        # A typo in the name leaves the release without the files, and a missing gate lets a smoke run upload.
        for leaf in ("nuget", "pypi"):
            with self.subTest(leaf=leaf):
                step = yaml_step(
                    (REPO / f".github/actions/{leaf}-build-default/action.yml").read_text(
                        encoding="utf-8"
                    ),
                    "Upload release asset step",
                )
                self.assertEqual("${{ inputs.smoke != 'true' }}", yaml_value(step, "if"))
                self.assertEqual(
                    f"release-asset-${{{{ inputs.branch }}}}-{leaf}",
                    yaml_value(step, "with", "name"),
                )
                self.assertEqual("1", yaml_value(step, "with", "retention-days"))

        # The wheel and sdist are attached as they are, so the upload takes the files rather than an archive.
        pypi = yaml_step(
            (REPO / ".github/actions/pypi-build-default/action.yml").read_text(encoding="utf-8"),
            "Upload release asset step",
        )
        self.assertEqual("${{ inputs.project-dir }}/dist/*", yaml_value(pypi, "with", "path"))
        self.assertEqual("error", yaml_value(pypi, "with", "if-no-files-found"))

        # Without merge-multiple the files land in a per-artifact subdirectory that ./Publish/* never attaches as files.
        task = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        download = yaml_step(task, "Download release asset artifacts step")
        self.assertEqual(
            "release-asset-${{ inputs.branch }}-*", yaml_value(download, "with", "pattern")
        )
        self.assertEqual("true", yaml_value(download, "with", "merge-multiple"))

    def test_nuget_artifact_name_matches_contracts_and_consumers(self) -> None:
        canonical_name = "nuget-build-"
        legacy_name = "nuget-push" + "-default"
        required_paths = (
            "GOVERNANCE.md",
            "WORKFLOW.md",
            ".github/actions/nuget-build-default/action.yml",
            "docs/reusable-workflows.md",
        )

        for relative_path in required_paths:
            with self.subTest(path=relative_path):
                content = (REPO / relative_path).read_text(encoding="utf-8")
                self.assertIn(canonical_name, content)

        # The prefix loop above passes on the action's own directory name, so it fails open alone.
        # A producer typo leaves the publish job downloading nothing, and a loose delete filter blanket-deletes.
        producer = (REPO / ".github/actions/nuget-build-default/action.yml").read_text(
            encoding="utf-8"
        )
        consumer = (REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8")
        self.assertRegex(
            producer, r"(?m)^[ \t]*name: nuget-build-\$\{\{ inputs\.branch \}\}[ \t]*$"
        )
        self.assertRegex(
            consumer, r"(?m)^[ \t]*name: nuget-build-\$\{\{ github\.ref_name \}\}[ \t]*$"
        )
        self.assertIn('select(.name == "nuget-build-" + env.GITHUB_REF_NAME)', consumer)

        tracked_text = run(
            ["git", "grep", "-n", legacy_name],
            cwd=REPO,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual("", tracked_text.stdout)
        self.assertEqual(1, tracked_text.returncode)

    def test_hub_release_task_never_pushes_to_a_package_registry(self) -> None:
        # A push from here carries this repository's job_workflow_ref claim, which every adopter's registry rejects.
        forbidden = ("NuGet/login", "nuget push", "gh-action-pypi-publish")
        hub_owned = (
            ".github/workflows/build-release-task.yml",
            ".github/actions/nuget-build-default/action.yml",
            ".github/actions/pypi-build-default/action.yml",
        )

        for relative_path in hub_owned:
            content = (REPO / relative_path).read_text(encoding="utf-8")
            for marker in forbidden:
                with self.subTest(path=relative_path, marker=marker):
                    self.assertNotIn(marker, content)

        # The caller stub is where those pushes belong, so the documented stub must still carry them.
        # Without this floor the assertions above would also pass if the release chain stopped publishing entirely.
        stub_text = (REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8")
        for marker in ("NuGet/login", "nuget push", "gh-action-pypi-publish"):
            with self.subTest(marker=marker):
                self.assertIn(marker, stub_text)

    def test_package_jobs_forward_smoke_to_each_leaf(self) -> None:
        """A leaf skips its upload only on the smoke value it is handed, so each leaf must be handed it."""
        workflow = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        jobs = job_texts(workflow)
        leaves = {
            "build-nuget": (
                "./.github/actions/build-nuget",
                "$/.github/actions/nuget-build-default",
            ),
            "build-pypi": ("./.github/actions/build-pypi", "$/.github/actions/pypi-build-default"),
        }
        for job, expected in leaves.items():
            steps: list[str] = re.findall(r"(?m)^      - name: (.*)$", jobs[job])
            called = {}
            # A leaf is the caller's hook named for the job, or the hub default standing in for it.
            for name in steps:
                step = yaml_step(jobs[job], name)
                uses = yaml_value(step, "uses") or ""
                if uses == f"./.github/actions/{job}" or uses.endswith("-default"):
                    called[uses] = yaml_value(step, "with", "smoke")
            with self.subTest(job=job):
                self.assertEqual(set(expected), set(called))
                for uses, smoke in called.items():
                    self.assertEqual("${{ inputs.smoke }}", smoke, uses)
        for leaf in ("nuget-build-default", "pypi-build-default"):
            action = (REPO / f".github/actions/{leaf}/action.yml").read_text(encoding="utf-8")
            with self.subTest(leaf=leaf):
                self.assertIsNotNone(yaml_value(action, "inputs", "smoke"))
                self.assertIn("if: ${{ inputs.smoke != 'true' }}", action)

    def test_a_rerun_release_leaves_latest_on_a_newer_one(self) -> None:
        """make_latest is decided against the current Latest release, so a late re-run cannot take the flag from a newer version."""
        workflow = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        create = yaml_step(workflow, "Create GitHub release step")
        decide = yaml_step(workflow, "Decide latest release step")
        self.assertEqual(
            "${{ steps.latest.outputs.make_latest }}", yaml_value(create, "with", "make_latest")
        )
        # A narrower decide condition would leave make_latest empty on a create, which restores the default.
        self.assertEqual(yaml_value(create, "if"), yaml_value(decide, "if"))
        self.assertLess(
            workflow.index("      - name: Decide latest release step\n"),
            workflow.index("      - name: Create GitHub release step\n"),
        )
        script = step_script_text(workflow, "Decide latest release step")
        # The stand-in answers releases/latest with LATEST, or fails the way gh does with FAILURE.
        gh = (
            "#!/usr/bin/env bash\n"
            'if [ -n "${FAILURE:-}" ]; then echo "gh: $FAILURE" >&2; exit 1; fi\n'
            'echo "$LATEST"\n'
        )
        cases = [
            ("a newer main release", "main", "2.0.11", {"LATEST": "2.0.10"}, "true"),
            ("a re-run older main release", "main", "2.0.10", {"LATEST": "2.0.11"}, "false"),
            ("a numeric rather than a text order", "main", "2.0.10", {"LATEST": "2.0.9"}, "true"),
            ("a refresh of the Latest release", "main", "2.0.11", {"LATEST": "2.0.11"}, "true"),
            ("a v-prefixed Latest tag", "main", "2.0.11", {"LATEST": "v2.0.10"}, "true"),
            ("no Latest release yet", "main", "1.0.0", {"FAILURE": "Not Found (HTTP 404)"}, "true"),
            ("a prerelease", "develop", "2.0.12-g1234567", {"FAILURE": "never read"}, "false"),
            (
                "an unreadable Latest release",
                "main",
                "2.0.11",
                {"FAILURE": "Bad gateway (HTTP 502)"},
                None,
            ),
        ]
        for label, branch, tag, answer, want in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                bin_dir = Path(scratch) / "bin"
                bin_dir.mkdir()
                (bin_dir / "gh").write_text(gh, encoding="utf-8")
                (bin_dir / "gh").chmod(0o755)
                temp = Path(scratch) / "temp"
                temp.mkdir()
                code, stdout, stderr, written = run_step_script(
                    script,
                    Path(scratch),
                    {
                        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
                        "TMPDIR": str(temp),
                        "BRANCH": branch,
                        "TAG": tag,
                        "GITHUB_REPOSITORY": "acme/widget",
                        **answer,
                    },
                )
                self.assertEqual([], list(temp.iterdir()), "the step left a temporary file")
                if want is None:
                    self.assertEqual(1, code)
                    self.assertIn("::error::", stdout)
                    self.assertEqual("", written)
                else:
                    self.assertEqual(0, code, stdout + stderr)
                    self.assertEqual(f"make_latest={want}\n", written)

    def test_only_a_missing_release_reads_as_no_release(self) -> None:
        """Only gh's not-found answer sets exists=false, and any other failed read fails the step.

        A failed read taken as no release would send a scheduled re-run down the create path. The
        stand-in logs its call and answers it, or fails with FAILURE on stderr the way gh api does.
        The call is pinned as well, since a stand-in ignoring its call would accept `gh release view`.
        That command reports a failed published lookup beside an empty draft lookup as not found.
        """
        workflow = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        script = step_script_text(workflow, "Check for existing release step")
        gh = (
            "#!/usr/bin/env bash\n"
            'printf \'%s\\n\' "$*" >> "$GH_LOG"\n'
            'if [ -n "${FAILURE:-}" ]; then echo "$FAILURE" >&2; exit 1; fi\n'
        )
        cases = [
            ("an existing release", "schedule", {}, "true"),
            ("an existing release on a dispatch", "workflow_dispatch", {}, "true"),
            ("no release", "schedule", {"FAILURE": "gh: Not Found (HTTP 404)"}, "false"),
            ("a server error", "schedule", {"FAILURE": "gh: Bad Gateway (HTTP 502)"}, None),
            (
                "a rate limit",
                "schedule",
                {"FAILURE": "gh: API rate limit exceeded (HTTP 403)"},
                None,
            ),
            ("an auth error", "schedule", {"FAILURE": "gh: Bad credentials (HTTP 401)"}, None),
        ]
        for label, event, answer, want in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as scratch:
                bin_dir = Path(scratch) / "bin"
                bin_dir.mkdir()
                (bin_dir / "gh").write_text(gh, encoding="utf-8")
                (bin_dir / "gh").chmod(0o755)
                temp = Path(scratch) / "temp"
                temp.mkdir()
                code, stdout, stderr, written = run_step_script(
                    script,
                    Path(scratch),
                    {
                        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
                        "TMPDIR": str(temp),
                        "TAG": "1.2.3",
                        "GITHUB_REPOSITORY": "acme/widget",
                        "GITHUB_EVENT_NAME": event,
                        "GH_LOG": str(Path(scratch) / "gh.log"),
                        **answer,
                    },
                )
                self.assertEqual([], list(temp.iterdir()), "the step left a temporary file")
                self.assertEqual(
                    "api --silent repos/acme/widget/releases/tags/1.2.3\n",
                    (Path(scratch) / "gh.log").read_text(encoding="utf-8"),
                )
                if want is None:
                    self.assertEqual(1, code)
                    self.assertIn("::error::", stdout)
                    self.assertIn(answer["FAILURE"], stderr)
                    self.assertEqual("", written)
                else:
                    self.assertEqual(0, code, stdout + stderr)
                    self.assertEqual(f"exists={want}\n", written)
                    if event == "workflow_dispatch":
                        self.assertIn("workflow_dispatch will refresh it", stdout)

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "the step runs jq")
    def test_the_sweep_issue_step_leaves_no_file_whether_it_files_or_refuses(self) -> None:
        """The stand-ins answer every gh and uv call, and an edit reads the work list before its removal."""
        workflow = REPO / ".github/workflows/canonical-review-sweep.yml"
        script = step_script(workflow, "File or close the sweep issue step")
        title = "Canonical content review sweep"
        stubs = {
            "gh": 'if [ "$2" = list ]; then echo "$ISSUES"; else grep -q units "${@: -1}"; fi\n',
            "uv": "echo '{\"orphanedPasses\": []}'\n",
        }
        for label, listed, want in (("filed", title, 0), ("refused", "Another title", 1)):
            with self.subTest(label):
                root = Path(self.enterContext(tempfile.TemporaryDirectory()))
                tools, temp = root / "bin", root / "temp"
                tools.mkdir()
                temp.mkdir()
                (temp / "sweep.md").write_text("units\n", encoding="utf-8")
                for name, body in stubs.items():
                    (tools / name).write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
                    (tools / name).chmod(0o755)
                code, stdout, stderr, _ = run_step_script(
                    script,
                    REPO,
                    {
                        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
                        "RUNNER_TEMP": str(temp),
                        "GITHUB_REPOSITORY": "acme/widget",
                        "OWED": "1",
                        "LABEL": "canonical-sweep",
                        "TITLE": title,
                        "ISSUES": json.dumps([{"number": 7, "title": listed}]),
                    },
                    scratch=root,
                )
                self.assertEqual((want, []), (code, list(temp.iterdir())), stdout + stderr)

    def test_pull_request_stubs_filter_no_base_branch(self) -> None:
        """A retarget fires edited, which no stub listens for, so a base filter would strand a retargeted pull request."""
        stubs = (
            ".github/workflows/test-pull-request.yml",
            "catalog/snippets/workflows/test-pull-request.yml",
            "catalog/snippets/workflows/test-pull-request-smoke.yml",
        )
        texts = {stub: (REPO / stub).read_text(encoding="utf-8") for stub in stubs}
        blocks = yaml_blocks((REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8"))
        texts.update(
            {f"docs block {i}": b for i, b in enumerate(blocks) if "\n  pull_request:" in b}
        )
        for label, text in texts.items():
            with self.subTest(label):
                trigger = text.split("\non:\n", 1)[1].split("\n\n", 1)[0]
                self.assertIn("  pull_request:\n", trigger + "\n")
                self.assertNotRegex(trigger, r"(?m)^  pull_request:\n    ")

    def test_smoke_caller_stub_is_its_snippet_but_for_its_pins(self) -> None:
        """The documented release-with-smoke stub is the catalog snippet with its hub pins as placeholders, so the two cannot drift."""
        stub = (REPO / "catalog/snippets/workflows/test-pull-request-smoke.yml").read_text(
            encoding="utf-8"
        )
        blocks = yaml_blocks((REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8"))
        self.assertNotEqual(stub, documented(stub))
        self.assertIn(documented(stub), blocks)
        self.assertIn("smoke: true", stub)
        self.assertIn(
            "    if: github.event_name == 'workflow_dispatch' || needs.changes.outputs.release == 'true'\n",
            stub,
        )

    def test_documented_hub_pins_are_placeholders_and_snippet_pins_are_literal(self) -> None:
        """No Dependabot scan reads a pin quoted in a document, so a literal there only goes stale.

        A snippet keeps a literal minimum known-good pin instead, since the pin gate scans it.
        The scan reads every hub reference, so one that drops its tag comment is still judged.
        """
        doc = (REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8")
        blocks = yaml_blocks(doc)
        pins = [m.group(2) for block in blocks for m in HUB_PIN.finditer(block)]
        self.assertTrue(pins)
        for pin in pins:
            with self.subTest(pin):
                self.assertEqual("<hub-main-commit-sha> # <release-tag>", pin)
        snippets = sorted((REPO / "catalog/snippets/workflows").glob("*.yml"))
        literal = [
            (s.name, m.group(2))
            for s in snippets
            for m in HUB_PIN.finditer(s.read_text(encoding="utf-8"))
        ]
        self.assertTrue(literal)
        for name, pin in literal:
            with self.subTest(name):
                self.assertRegex(pin, r"^[0-9a-f]{40} # \d+\.\d+\.\d+$")
        merge_bot = (REPO / "catalog/snippets/workflows/merge-bot-pull-request.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn(documented(merge_bot), blocks)

    def test_release_asset_hook_upload_stays_with_the_task(self) -> None:
        workflow = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        jobs = re.split(r"(?m)^  (?=[a-z][a-z-]*:\n)", workflow.split("\njobs:\n", 1)[1])
        by_name = {block.split(":", 1)[0]: block for block in jobs if block.strip()}
        job = by_name["build-release-asset"]
        steps = re.split(r"(?m)^      - name: ", job)
        upload = next(step for step in steps if step.startswith("Upload release asset step"))

        self.assertIn("if: ${{ !inputs.smoke }}", upload)
        self.assertIn("retention-days: 1", upload)
        self.assertIn("name: release-asset-${{ inputs.branch }}-build-release-asset", upload)
        self.assertNotIn("upload-artifact", "".join(s for s in steps if s is not upload))
        self.assertIn("uses: ./.github/actions/build-release-asset", job)
        self.assertRegex(job, r"(?m)^    if: \$\{\{ inputs\.enable_release_asset \}\}$")
        check = next(step for step in steps if step.startswith("Check release asset output step"))
        self.assertIn("-type f -print -quit", check)
        self.assertIn("\\( ! -type f -o -name '.*' \\)", check)

        for consumer in ("github-release", "build-docker"):
            with self.subTest(consumer=consumer):
                needs = re.search(r"(?m)^    needs: \[(.*)\]$", by_name[consumer])
                self.assertIsNotNone(needs)
                assert needs is not None
                self.assertIn("build-release-asset", [n.strip() for n in needs[1].split(",")])

        self.assertRegex(
            workflow,
            r"(?m)^      enable_release_asset:\n        required: false\n"
            r"        type: boolean\n        default: false$",
        )

    def test_publish_requires_successful_validation(self) -> None:
        workflow = (REPO / ".github/workflows/publish-release.yml").read_text(encoding="utf-8")
        files_spec = (REPO / "spec/files.json").read_text(encoding="utf-8")

        self.assertIn(
            "      ${{ needs.plan.outputs.publish == 'true' && needs.validate.result == 'success'\n"
            "      && needs.windows-test.result == 'success' && needs.nuget-consume-test.result == 'success'\n"
            "      && needs.pypi-consume-test.result == 'success' }}\n",
            workflow,
        )
        self.assertIn("\"needs.validate.result == 'success'\"", files_spec)

        # WORKFLOW.md D1.2: the pull request and the publisher reach each package consume self-test.
        pull_request = (REPO / ".github/workflows/test-pull-request.yml").read_text("utf-8")
        for job, task in (
            ("nuget-consume-test", "test-nuget-consume-task.yml"),
            ("pypi-consume-test", "test-pypi-consume-task.yml"),
        ):
            for caller in (workflow, pull_request):
                with self.subTest(job=job):
                    body = job_texts(caller)[job]
                    self.assertIn(f"    uses: ./.github/workflows/{task}\n", body)
            self.assertIn(
                "    needs: [ plan ]\n    if: ${{ needs.plan.outputs.publish == 'true' }}\n",
                job_texts(workflow)[job],
            )
        self.assertIn(
            "    needs: [ plan, validate, windows-test, nuget-consume-test, pypi-consume-test ]\n",
            job_texts(workflow)["publish"],
        )

    def test_main_only_job_skip_passes_only_off_the_way_to_main(self) -> None:
        """WORKFLOW.md D1.5: a main-only job's skip passes only on a run whose event and base branch leave it out."""
        script = step_script(
            REPO / ".github/workflows/test-pull-request.yml", "Check workflow results step"
        )
        fragments = [
            textwrap.dedent(block)
            for block in yaml_blocks((REPO / "docs/reusable-workflows.md").read_text("utf-8"))
            if "needs.test-platforms.result }}" in block and "GITHUB_BASE_REF" in block
        ]
        self.assertEqual(1, len(fragments))
        runs = (
            ("pull_request", "develop"),
            ("pull_request", "feature/base"),
            ("pull_request", "main"),
            ("push", ""),
            ("workflow_dispatch", ""),
        )
        for job, source in (("windows-test", script), ("test-platforms", fragments[0])):
            for event, base in runs:
                for result in ("success", "skipped", "failure", "cancelled"):
                    with (
                        self.subTest(job=job, event=event, base=base, result=result),
                        tempfile.TemporaryDirectory() as scratch,
                    ):
                        text = source.replace(f"${{{{ needs.{job}.result }}}}", result)
                        text = re.sub(r"\$\{\{ needs\.[a-z-]+\.result \}\}", "success", text)
                        self.assertNotIn("${{", text)
                        env = {"GITHUB_EVENT_NAME": event, "GITHUB_BASE_REF": base}
                        status, _, stderr, _ = run_step_script(text, Path(scratch), env)
                        off_main = event != "workflow_dispatch" and base != "main"
                        passes = result == "success" or (result == "skipped" and off_main)
                        self.assertEqual(0 if passes else 1, status, stderr)

    def test_main_only_job_condition_matches_what_the_aggregator_accepts(self) -> None:
        """WORKFLOW.md D1.2: the hub's Windows job and the documented example carry the main-only condition."""
        condition = (
            "    if: github.event_name == 'workflow_dispatch' || github.base_ref == 'main'\n"
        )
        workflow = (REPO / ".github/workflows/test-pull-request.yml").read_text(encoding="utf-8")
        self.assertIn(f"  windows-test:\n    name: Windows unit test job\n{condition}", workflow)
        doc = (REPO / "docs/reusable-workflows.md").read_text(encoding="utf-8")
        self.assertIn(f"  test-platforms:\n    name: Test platforms job\n{condition}", doc)

    def test_no_bare_whitespace_predicate_in_the_block_scanner(self) -> None:
        r"""The block scanner names the characters it calls whitespace, everywhere.

        Python calls a character whitespace, or a line ending, where a renderer keeps it as
        content. A comparison needing a wider class than the characters it names states that
        inline and says why. The exemptions are counted so a second cannot be added quietly.

        The functions named below are read, and module-level code is not. A predicate outside
        them is caught by the behaviour cases or not at all.
        """
        # The detector is run against source written to fail it.
        # One that only ever sees a clean file can stop working with nothing to show for it.
        dirty = [
            "    return line.strip()",
            "    return line.split(None)",
            "    return line.split(maxsplit=1)",
            "    return line.rsplit()",
            "    return line.isspace()",
            "    return line.lstrip()",
            "    return line.rstrip()",
            "    return line.splitlines()",
            "    return str.strip(line)",
            '    return re.sub(r"\\s", "", line)',
        ]
        for line in dirty:
            with self.subTest(dirty=line.strip()):
                self.assertEqual(([line.strip()], 0), bare_whitespace_predicates(line))
        self.assertEqual(([], 0), bare_whitespace_predicates('    return line.strip(" \t")'))
        # Whitespace before a named argument does not make it unnamed.
        self.assertEqual(([], 0), bare_whitespace_predicates('    return line.strip( " ")'))
        # A keyword names the characters as plainly as a position does.
        # `ruff format` leaves both alone, so neither may be reported.
        self.assertEqual(([], 0), bare_whitespace_predicates('    return line.split(sep=" ")'))
        # Either quote spells a literal, since a formatter's choice is not a naming rule.
        self.assertEqual(([], 0), bare_whitespace_predicates("    return line.strip(' \\t')"))
        # The dot is the anchor, so a bare word in prose is not a call.
        self.assertEqual(([], 0), bare_whitespace_predicates("    # the split() of an info string"))
        # A prefix does not stop a literal naming its characters.
        self.assertEqual(([], 0), bare_whitespace_predicates('    return data.strip(b" \\t")'))
        # Two letters is the longest prefix, and either case spells it.
        self.assertEqual(([], 0), bare_whitespace_predicates('    return line.strip(rb" ")'))
        self.assertEqual(([], 0), bare_whitespace_predicates('    return line.strip(B" ")'))
        # An f-string names nothing, whatever it interpolates.
        self.assertEqual(
            (['return line.strip(f" {ws}")'], 0),
            bare_whitespace_predicates('    return line.strip(f" {ws}")'),
        )
        # A sentence naming a method is prose, not a call, and this file's comments are read.
        self.assertEqual(
            ([], 0),
            bare_whitespace_predicates("    # the .split (first word) of the info string"),
        )
        self.assertEqual(
            ([], 1), bare_whitespace_predicates("    x = y.split()  # any-whitespace:")
        )
        # The marker's colon is load-bearing, since the word alone appears in ordinary prose.
        self.assertEqual(
            (["x = y.split()  # any-whitespace"], 0),
            bare_whitespace_predicates("    x = y.split()  # any-whitespace"),
        )
        # Exemptions are counted per predicate, so two on one line cannot pass as one.
        self.assertEqual(
            ([], 2),
            bare_whitespace_predicates("    x = y.split() + z.strip()  # any-whitespace:"),
        )

        offenders: list[tuple[str, str]] = []
        exempt = 0
        for function in (
            fenced_blocks,
            shell_blocks,
            yaml_blocks,
            mislabeled_posix_blocks,
            fenced_shell_block,
        ):
            found, marked = bare_whitespace_predicates(inspect.getsource(function))
            offenders.extend((function.__name__, line) for line in found)
            exempt += marked
        self.assertEqual([], offenders, "a whitespace predicate here names its characters")
        # The escape hatch is the narrow kind, so it is counted rather than trusted.
        self.assertEqual(1, exempt, "each reasoned exception is reviewed on its own")

    def test_shell_block_extractor_reads_every_fence_shape(self) -> None:
        """A block the extractor skips is a block the guard silently never tests.

        Each case pins one rule. A rule no case exercises can be dropped without any test
        noticing, so a rule added to the extractor is owed a case here. The read cases are the
        shapes this scan accepts rather than the ones these documents happen to use. This is
        because a rule is worth pinning before a document reaches for it.
        """
        read = [
            ("three backticks", "```bash\nA=1\n```\n", ["A=1"]),
            ("a longer fence", "````bash\nB=2\n````\n", ["B=2"]),
            ("a closer longer than its opener", "```bash\nB=3\n````\n", ["B=3"]),
            ("a tilde fence", "~~~sh\nC=3\n~~~\n", ["C=3"]),
            ("a longer tilde fence", "~~~~sh\nC=4\n~~~~\n", ["C=4"]),
            ("a two-backtick run", "``bash\nC=5\n``\n", []),
            ("trailing space on the closer", "```bash\nC=8\n``` \n", ["C=8"]),
            ("a tab after the closer", "```bash\nC=9\n```\t\n", ["C=9"]),
            # The label is the first word of the info string, wherever the whitespace falls.
            ("space before the label", "``` bash\nC=11\n```\n", ["C=11"]),
            # A carriage return ends a line for a renderer, alone as well as paired.
            ("a lone carriage return", "```bash\rC=12\r```\r", ["C=12"]),
            ("carriage returns paired", "```bash\r\nC=13\r\n```\r\n", ["C=13"]),
            # The opener's indent is what the body is dedented by, not the closer's.
            ("a closer less indented than its opener", "- x\n\n  ```bash\n  C=10\n```\n", ["C=10"]),
            # A separator a renderer treats as text must not come back as a line ending.
            ("a line separator inside a body", "```bash\nC=6\u2028C=7\n```\n", ["C=6\u2028C=7"]),
            ("indented inside a list item", "- x\n\n  ```shell\n  D=4\n  ```\n", ["D=4"]),
            ("a closer three spaces in", "```bash\nD=5\n   ```\n", ["D=5"]),
            ("an info string with attributes", '```bash title="x"\nH=11\n```\n', ["H=11"]),
            ("a mixed-case label", "```Bash\nI=12\n```\n", ["I=12"]),
            ("an empty block", "```bash\n```\n", [""]),
            # A blank body line carries no indent to check and keeps what sits past the opener's.
            ("a whitespace-only body line", "  ```bash\n  A\n    \n  B\n  ```\n", ["A\n  \nB"]),
            # A blank line shorter than the opener's indent is still blank, and keeps nothing.
            ("a blank line shorter than the indent", "  ```bash\n  A\n \n  B\n  ```\n", ["A\n\nB"]),
            ("an empty body line", "  ```bash\n  A\n\n  B\n  ```\n", ["A\n\nB"]),
            ("a label that is not a shell", "```python\nK=15\n```\n", []),
            ("a label merely starting with one", "```shell-session\n$ x\n```\n", []),
            ("an info string of only spaces", "```   \nK=18\n```\n", []),
            ("an inline code span", "Run `bash` now.\n", []),
            # A run of mixed characters is not a fence run at all, so a body may carry one.
            ("a body mixing both fence characters", "```bash\nC=14=`~`\n```\n", ["C=14=`~`"]),
            ("two blocks back to back", "```bash\nL=1\n```\n```sh\nL=2\n```\n", ["L=1", "L=2"]),
        ]
        for name, markdown, expected in read:
            with self.subTest(read=name):
                self.assertEqual(expected, shell_blocks(markdown))

        refused = [
            ("on a list-marker line", "- ```bash\nM=1\n  ```\n"),
            ("in a blockquote", "> ```bash\nM=2\n> ```\n"),
            ("in a nested blockquote", "> > ```bash\nM=3\n> > ```\n"),
            ("behind a tab", "\t```bash\nM=4\n\t```\n"),
            ("four spaces in", "Para.\n\n    ```bash\n    M=5\n    ```\n"),
            ("a fence run mid-line", "text ```bash text\nM=6\n```\n"),
            (
                "a fence run inside an open block",
                "```bash\nprintf '%s' '```bash'\nM=6b\n```\n",
            ),
            # A fence run is one character repeated.
            # Here the run is the backticks and the tildes are its info string.
            # That info string carries a tilde, so the line is refused.
            ("a mixed fence run", "```~~~\nM=6c\n```~~~\n"),
            ("a backtick in the info string", "```bash `x`\nM=7\n```\n"),
            ("a tilde in a backtick fence's info", "```bash ~x\nM=7b\n```\n"),
            ("a tilde fence in a blockquote", "> ~~~bash\n> M=7c\n> ~~~\n"),
            # Only a space or a tab may follow a closing fence.
            # A scan accepting the no-break space returns a short block rather than raising.
            # This case then fails rather than passing by luck.
            (
                "a no-break space after the closer",
                "```bash\nM=7d\n```\u00a0\nrm -rf /\n```\u00a0\nM=7e\n```\n",
            ),
            # A closer matches its opener's character and is at least as long.
            # It carries nothing after it but spaces and tabs.
            ("a shorter fence closing a longer one", "````bash\nM=8\n```\nM=9\n````\n"),
            ("a tilde closing a backtick fence", "```bash\nM=10\n~~~\n"),
            ("trailing text on the closer", "```bash\nM=11\n``` no\n"),
            ("a fence indented past the bound inside a body", "```bash\nM=12\n    ```\n"),
            ("an unterminated block", "padding\n\n```bash\nM=13\n"),
            ("a body line indented partway", "- x\n\n  ```bash\n  M=14\n M=15\n  ```\n"),
            ("a body line at column zero", "- x\n\n  ```bash\n  M=16\nM=17\n  ```\n"),
            ("a tab where the indent should be", "  ```bash\n  M=18\n\tM=19\n  ```\n"),
            # A tab is not an indent even on an otherwise blank line.
            ("a body line of one tab", "  ```bash\n  M=25\n\t\n  M=26\n  ```\n"),
            # Only a space carries an indent.
            ("a body line opening on a no-break space", "  ```bash\n\u00a0\u00a0M=20\n  ```\n"),
            ("a body line of one no-break space", "  ```bash\n  M=21\n\u00a0\n  M=22\n  ```\n"),
            ("a body line of one form feed", "  ```bash\n  M=23\n\u000c\n  M=24\n  ```\n"),
        ]
        for name, markdown in refused:
            with self.subTest(refused=name), self.assertRaises(AssertionError):
                shell_blocks(markdown)

        # A closer shorter than its opener is refused as a bad close.
        with self.assertRaises(AssertionError) as short_close:
            shell_blocks("````bash\nM=8\n```\nM=9\n````\n")
        self.assertIn("does not close", str(short_close.exception))
        # The refusal names the offending line rather than wherever the scan stopped.
        with self.assertRaises(AssertionError) as unterminated:
            shell_blocks("padding\n\n```bash\nN=1\nN=2\n")
        self.assertIn("line 3", str(unterminated.exception))
        with self.assertRaises(AssertionError) as under_indented:
            shell_blocks("- x\n\n  ```bash\n  N=5\n N=6\n  ```\n")
        self.assertIn("line 5", str(under_indented.exception))
        with self.assertRaises(AssertionError) as midline:
            shell_blocks("ok\nok\n- ```bash\n")
        self.assertIn("line 3", str(midline.exception))
        # The line a block reports is its opener's, which only a failure would otherwise render.
        self.assertEqual(
            [(1, "bash"), (5, "sh")],
            [(b.line, b.label) for b in fenced_blocks("```bash\nN=3\n```\n\n```sh\nN=4\n```\n")],
        )
        # The single-block helper resolves exactly one block.
        # A rename leaving none and an edit leaving two each stop it testing what it names.
        two = "```bash\nmarker A\n```\n\n```sh\nmarker B\n```\n"
        self.assertEqual("marker A", fenced_shell_block("```bash\nmarker A\n```\n", "marker"))
        with self.assertRaises(AssertionError):
            fenced_shell_block(two, "marker")
        with self.assertRaises(AssertionError):
            fenced_shell_block("```bash\nnothing\n```\n", "marker")

    def test_audit_runnable_blocks_parse_as_printed(self) -> None:
        """Every bash block AUDIT.md tells the reader to run parses with its placeholders intact.

        No repository gate parses a snippet inside a Markdown file. Blocks here once shipped
        an unquoted `repo=<owner>/<repo>` and an unquoted `--repo <path-to-target-checkout>`,
        each of which bash parses as a redirection. So they died of a syntax error before any
        `set` header took effect. Checking the substituted form is what hid it, so this checks
        the printed form. It checks every shell label rather than `bash` alone, since the second
        of those snippets sat in a `shell`-labeled block.
        """
        audit = (REPO / "AUDIT.md").read_text(encoding="utf-8")
        blocks = shell_blocks(audit)
        self.assertTrue(blocks, "AUDIT.md carries no shell block")
        for source in blocks:
            # An empty block has no first line to name.
            # Naming the subTest must not be what fails when the document is what is wrong.
            with self.subTest(block=(source.splitlines() or [""])[0][:60]):
                parsed = run(
                    [bash_or_skip(), "-n", "-c", source],
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(0, parsed.returncode, parsed.stderr)

    def test_audit_probes_fail_before_local_path_checks(self) -> None:
        """AUDIT.md's ecosystem probe reports an API failure rather than reading it as a clean tree.

        A failed read that returns nothing looks exactly like a repository declaring no
        ecosystem. The probe therefore has to exit non-zero rather than print a MISSING line nobody
        can tell from a real finding.
        """
        audit = (REPO / "AUDIT.md").read_text(encoding="utf-8")
        probe = fenced_shell_block(audit, "package-ecosystem").replace(
            'repo="<owner>/<repo>"', "repo=owner/name"
        )
        fake_api = r"""
gh() {
  # The workflows leg answers the count its --jq filter would compute, since this stub runs no jq.
  case "$2" in
    repos/*/contents/.github/dependabot.yml\?*) printf '%s\n' '- package-ecosystem: github-actions' '- package-ecosystem: devcontainers' ;;
    repos/*/contents/.github/workflows\?*) printf '1\n' ;;
    repos/*/contents/.github\?*) printf '%s\n' .github/dependabot.yml .github/workflows ;;
    repos/*/contents\?*) printf '%s\n' .devcontainer .github ;;
    *) return 17 ;;
  esac
}
"""

        success = run(
            [bash_or_skip(), "-c", f"{fake_api}\n{probe}"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        failure = run([bash_or_skip(), "-c", f"gh() {{ return 17; }}\n{probe}"], check=False)
        # One read failing is the fail-open the "every read fails" case above cannot see.
        one_read_fails = run(
            [
                bash_or_skip(),
                "-c",
                f"{fake_api.replace('''repos/*/contents/.github\\?*) printf''', 'repos/*/contents/.github\\?*) return 17 ;; repos/*/never\\?*) printf')}\n{probe}",
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        # A declared name carrying a digit must not truncate to a shorter real name.
        # A commented-out entry must not count either.
        # This fixture carries one of each, so both ecosystems have to report as missing.
        missing_api = fake_api.replace(
            """printf '%s\\n' '- package-ecosystem: github-actions' '- package-ecosystem: devcontainers'""",
            """printf '%s\\n' '# - package-ecosystem: devcontainers' '  - package-ecosystem: \"github-actions2\"'""",
        )
        missing = run(
            [bash_or_skip(), "-c", f"{missing_api}\n{probe}"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        root_file_api = missing_api.replace(
            "printf '%s\\n' .devcontainer .github", "printf '%s\\n' .devcontainer.json .github"
        )
        self.assertNotEqual(root_file_api, missing_api)
        root_file = run(
            [bash_or_skip(), "-c", f"{root_file_api}\n{probe}"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

        self.assertEqual(0, success.returncode, success.stderr)
        self.assertIn("github-actions: present", success.stdout)
        self.assertIn("devcontainers: present", success.stdout)
        # Every read failing must stop the run, never reach the per-ecosystem lines.
        self.assertNotEqual(0, failure.returncode)
        # So must any single read failing, rather than reporting an absence it never established.
        self.assertNotEqual(0, one_read_fails.returncode, one_read_fails.stdout)
        # Both MISSING arms have to be reachable, or the block could stop reporting and still pass.
        self.assertEqual(0, missing.returncode, missing.stderr)
        self.assertIn("github-actions: MISSING", missing.stdout)
        self.assertIn("devcontainers: MISSING", missing.stdout)
        self.assertEqual(0, root_file.returncode, root_file.stderr)
        self.assertIn("devcontainers: MISSING", root_file.stdout)
        # The suppressed-output probe this guard replaced must not come back.
        self.assertNotIn(
            'gh api "repos/<owner>/<repo>/contents/$1?ref=<ground>" >/dev/null 2>&1',
            audit,
        )

    def run_python_tests_step(
        self,
        kind: str,
        tree: set[str] | dict[str, str],
        declared: bool,
        step_name: str = "Run Python tests step",
        extra_env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """Run one of the validator's Python steps over a constructed directory, against stub uv tools.

        The third value is what the step wrote to GITHUB_OUTPUT followed by every stub invocation.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        script = step_script_text(workflow, step_name)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        work, stubs = root / "work", root / "bin"
        contents = tree if isinstance(tree, dict) else dict.fromkeys(tree, "")
        for path, text in contents.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_text(text, encoding="utf-8")
        stubs.mkdir()
        # Each stub writes the report its real tool would, so the step's own report check is what decides.
        # The venv interpreter answers a version query with a version no host carries, so a test can tell it was asked.
        # It holds mypy, ruff, or pyright only where VENV_MYPY, VENV_RUFF, or VENV_PYRIGHT is set.
        # It logs a run of any of them the way the uv stubs log theirs.
        python_stub = (
            "#!/usr/bin/env bash\n"
            'case "$1 $2" in\n'
            '"-c "*find_spec*)\n'
            '  case "$2" in\n'
            '  *\'"mypy"\'*) [ -n "${VENV_MYPY:-}" ] ;;\n'
            '  *\'"ruff"\'*) [ -n "${VENV_RUFF:-}" ] ;;\n'
            '  *\'"pyright"\'*) [ -n "${VENV_PYRIGHT:-}" ] ;;\n'
            "  *) exit 1 ;;\n"
            "  esac ;;\n"
            '"-c "*) echo 3.99 ;;\n'
            '"-m mypy" | "-m ruff" | "-m pyright") echo "python $*" >> "$STUB_LOG" ;;\n'
            "*) echo x > coverage.xml ;;\n"
            "esac\n"
        )
        stub = (
            "#!/usr/bin/env bash\n"
            'echo "${0##*/} $*${UV_PYTHON:+ [UV_PYTHON=$UV_PYTHON]}" >> "$STUB_LOG"\n'
            'case " $* " in\n'
            '*" venv "*) mkdir -p .venv/bin && printf %s "$PYTHON_STUB" > .venv/bin/python && chmod +x .venv/bin/python ;;\n'
            '*" unittest "*) exit "${UNITTEST_EXIT:-0}" ;;\n'
            '*" pytest "*|*" xml "*) echo x > coverage.xml ;;\n'
            "esac\n"
        )
        for venv_python in work.glob("**/.venv/bin/python"):
            venv_python.write_text(python_stub, encoding="utf-8")
            venv_python.chmod(0o755)
        for name in ("uv", "uvx"):
            (stubs / name).write_text(stub, encoding="utf-8")
            (stubs / name).chmod(0o755)
        log = root / "log"
        log.write_text("", encoding="utf-8")
        base = {name: value for name, value in os.environ.items() if name != "UV_PYTHON"}
        code, stdout, _, written = run_step_script(
            script,
            work,
            {
                "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
                "PYTHON_STUB": python_stub,
                "PYTHON_PROJECTS": f"{kind}\t.\n",
                "DECLARED": "true" if declared else "false",
                "STUB_LOG": str(log),
                **(extra_env or {}),
            },
            scratch=root,
            base=base,
        )
        return code, stdout, written + log.read_text(encoding="utf-8")

    @unittest.skipUnless(
        shutil.which("bash") and os.name == "posix",
        "runs stand-in tools only a POSIX host can execute",
    )
    def test_undeclared_root_keeps_the_old_gate(self) -> None:
        """A caller declaring nothing runs only a pytest suite beside a manifest, as before the input existed."""
        cases = {
            "uv project with tests": ("uv", {"pyproject.toml", "uv.lock", "tests/test_a.py"}, True),
            "pip project with tests": (
                "pip",
                {"pyproject.toml", "requirements.txt", "tests/test_a.py"},
                True,
            ),
            "uv project with no tests": ("uv", {"pyproject.toml", "uv.lock"}, False),
            "uv project whose tests/ holds only fixtures": (
                "uv",
                {"pyproject.toml", "uv.lock", "tests/fixtures/data.json"},
                True,
            ),
            "lint-only root with tests": (
                "lint-only",
                {"pyproject.toml", "tests/test_a.py"},
                False,
            ),
            "project with no manifest": (
                "unsupported",
                {"pyproject.toml", "tests/test_a.py"},
                False,
            ),
        }
        for label, (kind, tree, runs) in cases.items():
            with self.subTest(label):
                code, _, output = self.run_python_tests_step(kind, tree, declared=False)
                self.assertEqual(0, code)
                self.assertIn("files=./coverage.xml" if runs else "files=\n", output)

    @unittest.skipUnless(
        shutil.which("bash") and os.name == "posix",
        "runs stand-in tools only a POSIX host can execute",
    )
    def test_lint_installs_a_declared_pip_directory_under_the_lint_interpreter(self) -> None:
        """The step-scoped UV_PYTHON carrying the lint job's interpreter reaches every uv call the install makes."""
        tree = {"pyproject.toml": "[tool.mypy]\n", "requirements.txt": ""}
        env = {"UV_PYTHON": "3.14"}
        code, _, written = self.run_python_tests_step(
            "pip", tree, True, step_name="Sync Python dependencies step", extra_env=env
        )
        self.assertEqual(0, code)
        self.assertIn("uv venv [UV_PYTHON=3.14]", written)
        self.assertIn("uv pip install -r requirements.txt [UV_PYTHON=3.14]", written)
        code, _, written = self.run_python_tests_step(
            "pip", tree, False, step_name="Sync Python dependencies step", extra_env=env
        )
        self.assertEqual((0, ""), (code, written))

    def test_lint_runs_under_the_first_named_interpreter(self) -> None:
        """The lint job's interpreter is the first entry the test-matrix job validated, refused off the selected line."""
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["lint"]
        self.assertIn("    needs: test-matrix\n", job.split("\n    steps:\n", 1)[0])
        self.assertNotIn("Validate python-versions input step", job)
        resolve = "      - name: Resolve lint Python version step\n"
        setup = "      - name: Setup uv step\n"
        self.assertLess(job.index(resolve), job.index(setup))
        self.assertEqual(
            '"3.13"', yaml_value(yaml_step(job, "Setup uv step"), "with", "python-version")
        )
        for step in (
            "Sync Python dependencies step",
            "Lint Python step",
            "Check Python formatting step",
            "Type check Python step",
        ):
            with self.subTest(step=step):
                self.assertEqual(
                    "${{ steps.lint-python.outputs.version }}",
                    yaml_value(yaml_step(job, step), "env", "UV_PYTHON"),
                )
        for step in ("Check prose step", "Check repo gates step"):
            with self.subTest(step=step):
                self.assertIsNone(yaml_value(yaml_step(job, step), "env", "UV_PYTHON"))
        self.assertIsNone(
            yaml_value(yaml_step(job, "Sync Python dependencies step"), "env", "PYTHON_VERSIONS")
        )
        self.assertEqual(
            "steps.python.outputs.any == 'true'",
            yaml_value(yaml_step(job, "Resolve lint Python version step"), "if"),
        )
        resolve_step = yaml_step(job, "Resolve lint Python version step")
        self.assertEqual(
            "${{ fromJSON(needs.test-matrix.outputs.versions)[0] }}",
            yaml_value(resolve_step, "env", "VERSION"),
        )
        self.assertIsNone(yaml_value(resolve_step, "env", "PYTHON_VERSIONS"))
        self.assertIsNone(yaml_value(resolve_step, "env", "SELECTED"))
        script = step_script_text(job, "Resolve lint Python version step")
        self.assertNotIn("jq", script)
        self.assertNotIn("::error::", script)
        with tempfile.TemporaryDirectory() as scratch:
            code, stdout, stderr, written = run_step_script(
                script, Path(scratch), {"VERSION": "3.14"}
            )
        self.assertEqual((0, "version=3.14\n"), (code, written), stdout + stderr)

    @unittest.skipUnless(
        shutil.which("bash") and os.name == "posix",
        "runs stand-in tools only a POSIX host can execute",
    )
    def test_type_check_picks_its_checker_and_environment(self) -> None:
        """A declared directory owes a type check, run against its installed dependencies."""
        mypy_section = {
            "pyproject.toml": "[tool.mypy]\n",
            "requirements.txt": "",
            ".venv/bin/python": "",
        }
        standalone = {"pyproject.toml": "[tool.ruff]\n", "pyrightconfig.json": "{}"}
        pinned = {**mypy_section, "pyproject.toml": '[tool.mypy]\npython_version = "3.12"\n'}
        pinned_elsewhere = {
            **mypy_section,
            "pyproject.toml": '[tool.mypy]\n[tool.other]\npython_version = "3.12"\n',
        }
        pinned_unread = {**pinned, "mypy.ini": "[mypy]\n"}
        pinned_ini = {**mypy_section, "mypy.ini": "[mypy] ; note\npython_version: 3.12\n"}
        root_config = {"pyproject.toml": "[tool.mypy]\n", "sub/pyproject.toml": "[tool.ruff]\n"}
        in_sub = {"PYTHON_PROJECTS": "lint-only\tsub\n"}
        venv_mypy = {"VENV_MYPY": "1"}
        pyright_section = {**mypy_section, "pyproject.toml": "[tool.pyright]\n"}
        venv_pyright = {"VENV_PYRIGHT": "1"}
        cases = {
            "declared pip mypy reads the venv": (
                "pip",
                mypy_section,
                True,
                None,
                0,
                r"uvx mypy@latest --python-executable /\S+/\.venv/bin/python --python-version 3\.99\n",
            ),
            "declared pip mypy keeps a pinned python_version": (
                "pip",
                pinned,
                True,
                None,
                0,
                r"uvx mypy@latest --python-executable /\S+/\.venv/bin/python\n",
            ),
            "a python_version outside the mypy section is no pin": (
                "pip",
                pinned_elsewhere,
                True,
                None,
                0,
                r"--python-version 3\.99\n",
            ),
            "a pin in a config mypy does not load is no pin": (
                "pip",
                pinned_unread,
                True,
                None,
                0,
                r"--python-version 3\.99\n",
            ),
            "an INI pin written with a colon still pins": (
                "pip",
                pinned_ini,
                True,
                None,
                0,
                r"uvx mypy@latest --python-executable /\S+/\.venv/bin/python\n",
            ),
            "declared pip mypy installed in the venv runs there": (
                "pip",
                mypy_section,
                True,
                venv_mypy,
                0,
                r"^python -m mypy\n",
            ),
            "declared pip pyright reads the venv": (
                "pip",
                pyright_section,
                True,
                None,
                0,
                r"^uvx pyright@latest --pythonpath /\S+/\.venv/bin/python\n",
            ),
            "declared pip pyright installed in the venv runs there": (
                "pip",
                pyright_section,
                True,
                venv_pyright,
                0,
                r"^python -m pyright --pythonpath /\S+/\.venv/bin/python\n",
            ),
            "undeclared pip mypy keeps the old call": (
                "pip",
                mypy_section,
                False,
                None,
                0,
                r"uvx mypy@latest\n",
            ),
            "declared standalone pyright counts": (
                "lint-only",
                standalone,
                True,
                None,
                0,
                r"uvx pyright@latest\n",
            ),
            "declared setup.cfg mypy counts": (
                "lint-only",
                {"pyproject.toml": "[tool.ruff]\n", "setup.cfg": "[mypy]\n"},
                True,
                None,
                0,
                r"uvx mypy@latest\n",
            ),
            "declared subdirectory falls back to the root config": (
                "lint-only",
                root_config,
                True,
                in_sub,
                0,
                r"uvx mypy@latest sub\n",
            ),
            "undeclared standalone pyright is not read": (
                "lint-only",
                standalone,
                False,
                None,
                0,
                None,
            ),
            "declared with no checker fails": (
                "lint-only",
                {"pyproject.toml": ""},
                True,
                None,
                1,
                None,
            ),
            "uv runs its locked checker": (
                "uv",
                {"pyproject.toml": "[tool.mypy]\n"},
                True,
                None,
                0,
                r"uv run --project /\S+ mypy\n",
            ),
        }
        for label, (kind, tree, declared, env, code_expected, call) in cases.items():
            with self.subTest(label):
                code, stdout, written = self.run_python_tests_step(
                    kind, tree, declared, step_name="Type check Python step", extra_env=env
                )
                self.assertEqual(code_expected, code)
                if call is None:
                    self.assertNotIn("mypy", written.replace("[tool.mypy]", ""))
                    self.assertNotIn("pyright", written)
                else:
                    self.assertRegex(written, re.compile(call, re.MULTILINE))
                if env is in_sub:
                    self.assertIn("mypy in sub, configured in .", stdout)
                if env is venv_mypy or env is venv_pyright:
                    self.assertNotIn("uvx", written)

    @unittest.skipUnless(
        shutil.which("bash") and os.name == "posix",
        "runs stand-in tools only a POSIX host can execute",
    )
    def test_ruff_prefers_a_declared_pip_directory_venv(self) -> None:
        """A declared pip directory's ruff is the one its requirements pin, and uvx runs the hub's pin only where the venv lacks one."""
        pip_tree = {"pyproject.toml": "", "requirements.txt": "", ".venv/bin/python": ""}
        venv_ruff = {"VENV_RUFF": "1"}
        for step, args in (
            ("Lint Python step", "check --extend-exclude ./hub_fetch_run.py --force-exclude ."),
            (
                "Check Python formatting step",
                "format --check --extend-exclude ./hub_fetch_run.py --force-exclude .",
            ),
        ):
            cases = {
                "declared pip ruff installed in the venv runs there": (
                    "pip",
                    pip_tree,
                    True,
                    venv_ruff,
                    f"python -m ruff {args}\n",
                ),
                "declared pip with no venv ruff runs the pin": (
                    "pip",
                    pip_tree,
                    True,
                    None,
                    f"uvx ruff@9.9.9 {args}\n",
                ),
                "undeclared pip keeps the old call": (
                    "pip",
                    pip_tree,
                    False,
                    venv_ruff,
                    f"uvx ruff@9.9.9 {args}\n",
                ),
                "lint-only runs the pin": (
                    "lint-only",
                    pip_tree,
                    True,
                    venv_ruff,
                    f"uvx ruff@9.9.9 {args}\n",
                ),
                "a declared pip subdirectory reads its own venv": (
                    "pip",
                    {f"sub/{path}": text for path, text in pip_tree.items()},
                    True,
                    {**venv_ruff, "PYTHON_PROJECTS": "pip\tsub\n"},
                    f"python -m ruff {args}\n",
                ),
                "uv runs its locked ruff": (
                    "uv",
                    {"pyproject.toml": ""},
                    True,
                    venv_ruff,
                    f"uv run ruff {args}\n",
                ),
            }
            for label, (kind, tree, declared, env, call) in cases.items():
                with self.subTest(step=step, case=label):
                    code, _, written = self.run_python_tests_step(
                        kind,
                        tree,
                        declared,
                        step_name=step,
                        extra_env={"RUFF_VERSION": "9.9.9", **(env or {})},
                    )
                    self.assertEqual((0, call), (code, written))

    def run_tool_pins_step(self, manifest: str | None) -> tuple[int, str, str]:
        """Run the python-tool-pins action's step over a constructed manifest, or the hub's own where None."""
        action = REPO / ".github/actions/python-tool-pins"
        definition = action / "action.yml"
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        if manifest is not None:
            action = root / "action"
            action.mkdir()
            (action / "requirements.txt").write_text(manifest, encoding="utf-8")
        code, stdout, _, written = run_step_script(
            step_script(definition, "Read tool pins step"),
            root,
            {"GITHUB_ACTION_PATH": str(action)},
        )
        return code, stdout, written

    def test_tool_pins_read_exactly_one_ruff_pin(self) -> None:
        """The validator's uvx ruff runs the version the hub's Dependabot-tracked manifest pins."""
        manifest = (REPO / ".github/actions/python-tool-pins/requirements.txt").read_text(
            encoding="utf-8"
        )
        pinned: list[str] = re.findall(r"(?m)^ruff==([0-9][0-9A-Za-z.]*)$", manifest)
        self.assertEqual(1, len(pinned), manifest)
        self.assertEqual((0, f"ruff={pinned[0]}\n"), self.run_tool_pins_step(None)[::2])
        self.assertEqual(
            (0, "ruff=1.2.3\n"), self.run_tool_pins_step("# a comment\nruff==1.2.3\n")[::2]
        )
        for label, text in (
            ("no pin", "# nothing pinned\n"),
            ("a range rather than a pin", "ruff>=1.2.3\n"),
            ("two pins", "ruff==1.2.3\nruff==1.2.4\n"),
        ):
            with self.subTest(label):
                code, stdout, written = self.run_tool_pins_step(text)
                self.assertEqual((1, ""), (code, written))
                self.assertIn("must pin ruff on exactly one", stdout)

    def test_tool_pins_manifest_is_dependabot_tracked_on_both_branches(self) -> None:
        """A pin nothing bumps goes stale, so each branch's pip entry watches the manifest's directory."""
        config = (REPO / ".github/dependabot.yml").read_text(encoding="utf-8")
        watched = set()
        for entry in re.split(r"(?m)^  - ", config)[1:]:
            fields: dict[str, str] = dict(re.findall(r'(?m)^ *([\w-]+): "([^"]*)"$', entry))
            if fields.get("package-ecosystem") == "pip" and fields.get("directory") == (
                "/.github/actions/python-tool-pins"
            ):
                watched.add(fields.get("target-branch"))
        self.assertEqual({"main", "develop"}, watched)
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        self.assertNotIn("ruff@latest", workflow)
        self.assertIn("uses: $/.github/actions/python-tool-pins\n", workflow)

    def run_docker_pins_step(self, manifest: str | None) -> tuple[int, str, str, str]:
        """Run the docker-lint-pins action's step over a constructed manifest, or the hub's own where None.

        A constructed manifest sits in a hub-shaped tree beside a copy of docker_lint.py, which the step reads it through.
        """
        definition = REPO / ".github/actions/docker-lint-pins/action.yml"
        hub = REPO
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        if manifest is not None:
            hub = root / "hub"
            pins = hub / "scripts/docker-lint-pins/Dockerfile"
            pins.parent.mkdir(parents=True)
            pins.write_text(manifest, encoding="utf-8")
            shutil.copyfile(REPO / "scripts/docker_lint.py", hub / "scripts/docker_lint.py")
        temp = root / "temp"
        temp.mkdir()
        result = run_step_script(
            step_script(definition, "Read Docker lint pins step"),
            root,
            {
                "TMPDIR": str(temp),
                "GITHUB_ACTION_PATH": str(hub / ".github/actions/docker-lint-pins"),
                "DOCKER_LINT": str(hub / "scripts/docker_lint.py"),
            },
        )
        self.assertEqual([], list(temp.iterdir()), "the step left a temporary file")
        return result

    @unittest.skipUnless(
        shutil.which("python3") and os.name == "posix",
        "the step runs a Linux runner's python3, which a Windows host may not have on PATH",
    )
    def test_docker_pins_output_one_digest_pinned_reference_per_stage(self) -> None:
        """Each lint step runs the image the hub's Dependabot-tracked Dockerfile pins, never a moving tag."""
        stages = ["editorconfig-checker", "actionlint", "markdownlint", "cspell"]
        stages += ["shellcheck", "shfmt", "powershell"]
        digest = "@sha256:" + "a" * 64

        def manifest(skip: str = "", extra: str = "") -> str:
            lines = [f"FROM r.io/{s}:1.0{digest} AS {s}" for s in stages if s != skip]
            return "# A comment.\n" + "\n".join(lines) + "\n" + extra

        code, _, _, written = self.run_docker_pins_step(None)
        hub = dict(line.split("=", 1) for line in written.splitlines())
        self.assertEqual((0, stages), (code, list(hub)))
        for stage, image in hub.items():
            with self.subTest(stage=stage):
                self.assertRegex(image, r"^\S+:v?\d[^@/]*@sha256:[0-9a-f]{64}$")
        code, _, _, written = self.run_docker_pins_step(manifest())
        expected = "".join(f"{s}=r.io/{s}:1.0{digest}\n" for s in stages)
        self.assertEqual((0, expected), (code, written))
        for label, text, reason in (
            ("a stage missing", manifest(skip="shfmt"), "pins shfmt on no"),
            (
                "a stage named twice",
                manifest(extra=f"FROM r.io/x:2.0{digest} AS shfmt\n"),
                "names the shfmt stage twice",
            ),
            (
                "a moving tag",
                manifest(skip="shfmt", extra="FROM r.io/shfmt:latest AS shfmt\n"),
                "pins shfmt on no",
            ),
            (
                "no tag",
                manifest(skip="shfmt", extra=f"FROM r.io/shfmt{digest} AS shfmt\n"),
                "pins shfmt on no",
            ),
            (
                "an empty tag",
                manifest(skip="shfmt", extra=f"FROM r.io/shfmt:{digest} AS shfmt\n"),
                "pins shfmt on no",
            ),
        ):
            with self.subTest(label):
                code, stdout, stderr, written = self.run_docker_pins_step(text)
                self.assertEqual((1, ""), (code, written))
                errors = [line for line in stdout.splitlines() if line.startswith("::error::")]
                self.assertEqual(1, len(errors), stdout)
                self.assertIn("could not be read for its lint pins: RESULT failed: ", errors[0])
                self.assertIn(reason, errors[0])
                self.assertIn(reason, stderr)

    def test_docker_pins_reads_the_manifest_through_docker_lint_alone(self) -> None:
        """The action, the repo gate, and docker_lint.py share one parser, so they cannot disagree on a line."""
        definition = REPO / ".github/actions/docker-lint-pins/action.yml"
        script = step_script(definition, "Read Docker lint pins step")
        self.assertIn('python3 "$DOCKER_LINT"', script)
        self.assertNotRegex(script, r"\b(sed|grep|awk)\b|0-9a-f")
        text = definition.read_text(encoding="utf-8")
        self.assertIn("DOCKER_LINT: ${{ steps.locate.outputs.docker-lint }}\n", text)
        self.assertLess(
            text.index("- name: Locate Docker lint script step"),
            text.index("- name: Read Docker lint pins step"),
        )

    @unittest.skipUnless(
        shutil.which("bash") and os.name == "posix",
        "the step runs on a Linux runner, and Git Bash's pwd prints an MSYS path",
    )
    def test_docker_pins_names_the_docker_lint_script_in_its_own_hub_tree(self) -> None:
        """The lint steps pull through this path, so it is the script in the action's own hub tree."""
        definition = REPO / ".github/actions/docker-lint-pins/action.yml"
        script = step_script(definition, "Locate Docker lint script step")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        action = REPO / ".github/actions/docker-lint-pins"
        code, _, _, written = run_step_script(script, root, {"GITHUB_ACTION_PATH": str(action)})
        self.assertEqual(0, code)
        named = Path(written.removeprefix("docker-lint=").rstrip("\n"))
        self.assertTrue(written.startswith("docker-lint="), written)
        self.assertEqual((REPO / "scripts/docker_lint.py").resolve(), named.resolve())

    @unittest.skipUnless(
        shutil.which("bash") and os.name == "posix",
        "runs stand-in tools only a POSIX host can execute",
    )
    def test_the_editorconfig_step_pulls_through_docker_lint_before_it_runs(self) -> None:
        """A pull the shared retry gives up on fails the step before any container starts."""
        workflow = REPO / ".github/workflows/validate-task.yml"
        script = step_script(workflow, "Check EditorConfig step")
        image = "r.io/ec:1.0@sha256:" + "a" * 64
        for pull_exit, code, ran in ((0, 0, True), (1, 1, False)):
            with self.subTest(pull_exit=pull_exit):
                root = Path(self.enterContext(tempfile.TemporaryDirectory()))
                tools = root / "bin"
                tools.mkdir()
                stubs = {
                    "docker": 'echo "docker $*" >> "$STUB_ROOT/calls.log"\n',
                    "python3": 'echo "python3 $*" >> "$STUB_ROOT/calls.log"\nexit "$STUB_EXIT"\n',
                }
                for name, body in stubs.items():
                    stub = tools / name
                    stub.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
                    stub.chmod(0o755)
                code_seen, stdout, stderr, _ = run_step_script(
                    script,
                    root,
                    {
                        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
                        "STUB_ROOT": str(root),
                        "STUB_EXIT": str(pull_exit),
                        "DOCKER_LINT": "/hub/scripts/docker_lint.py",
                        "EDITORCONFIG_IMAGE": image,
                    },
                )
                log = (root / "calls.log").read_text(encoding="utf-8").splitlines()
                self.assertEqual(code, code_seen, stdout + stderr)
                self.assertEqual(f"python3 /hub/scripts/docker_lint.py --pull {image}", log[0])
                self.assertEqual(ran, any(line.startswith("docker run ") for line in log), log)
                self.assertFalse(any(line.startswith("docker pull") for line in log), log)

    def test_every_docker_step_pulls_through_the_shared_retry(self) -> None:
        """No step carries a pull loop of its own, so the retry and its schedule live in docker_lint.py alone."""
        workflow = REPO / ".github/workflows/validate-task.yml"
        text = workflow.read_text(encoding="utf-8")
        scripts = {}
        for job in job_texts(text).values():
            names: list[str] = re.findall(r"(?m)^ *- name: (.+)$", job)
            for name in names:
                if re.search(r"(?m)^ *run: \|", yaml_step(job, name)):
                    script = step_script_text(job, name)
                    script = "\n".join(
                        line for line in script.splitlines() if not line.lstrip().startswith("#")
                    )
                    if "docker run" in script:
                        scripts[name] = (yaml_step(job, name), script)
        self.assertIn("Check EditorConfig step", scripts)
        self.assertGreaterEqual(len(scripts), 3, list(scripts))
        # A one-line run: step is not collected above, so every container start in the file is counted.
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        collected = sum(script.count("docker run") for _, script in scripts.values())
        self.assertEqual(code.count("docker run"), collected)
        self.assertNotIn("docker pull", code)
        images: list[tuple[str, str]] = re.findall(r"(?m)^ *(\w+_IMAGE): (.+)$", text)
        self.assertGreaterEqual(len(images), 4, images)
        for variable, value in images:
            with self.subTest(variable=variable):
                self.assertRegex(value, r"^\$\{\{ steps\.docker-pins\.outputs\.[a-z-]+ \}\}$")
        for name, (step, script) in scripts.items():
            with self.subTest(step=name):
                self.assertIn("DOCKER_LINT: ${{ steps.docker-pins.outputs.docker-lint }}\n", step)
                runs = list(re.finditer(r'docker run [^\n]*?"\$(\w+_IMAGE)"', script))
                self.assertEqual(script.count("docker run"), len(runs), script)
                for run_match in runs:
                    pulled = re.search(
                        rf'(?m)^ *python3 "\$DOCKER_LINT"( --pull "\$\w+_IMAGE")*'
                        rf' --pull "\${run_match.group(1)}"',
                        script,
                    )
                    assert pulled is not None, run_match.group(0)
                    self.assertLess(pulled.start(), run_match.start(), run_match.group(0))

    def test_docker_pins_manifest_is_dependabot_tracked_on_both_branches(self) -> None:
        """A digest nothing bumps goes stale, so each branch's docker entry watches the manifest's directory.

        That directory is never under `/.github/`, since GitHub refuses a docker-ecosystem pull request
        that changes a file there and Dependabot reports the update as `dependency_file_not_supported`.
        """
        manifest_dir = "/" + str(PurePosixPath(docker_lint.PIN_MANIFEST).parent)
        self.assertFalse(manifest_dir.startswith("/.github/"), manifest_dir)
        config = (REPO / ".github/dependabot.yml").read_text(encoding="utf-8")
        watched = set()
        for entry in re.split(r"(?m)^  - ", config)[1:]:
            fields: dict[str, str] = dict(re.findall(r'(?m)^ *([\w-]+): "([^"]*)"$', entry))
            if (
                fields.get("package-ecosystem") == "docker"
                and fields.get("directory") == manifest_dir
            ):
                watched.add(fields.get("target-branch"))
        self.assertEqual({"main", "develop"}, watched)
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        self.assertNotIn("--pull=always", workflow)
        self.assertNotRegex(workflow, r"docker run [^\n]*:(latest|stable)\b")
        self.assertIn("uses: $/.github/actions/docker-lint-pins\n", workflow)

    @unittest.skipUnless(
        shutil.which("bash") and os.name == "posix",
        "runs stand-in tools only a POSIX host can execute",
    )
    def test_a_declared_directory_owes_a_runnable_suite(self) -> None:
        code, _, output = self.run_python_tests_step(
            "lint-only", {"pyproject.toml", "tests/test_a.py"}, declared=True
        )
        self.assertEqual(0, code)
        self.assertTrue(output.startswith("files=./coverage.xml\n"), output)
        for label, kind, tree, message in (
            ("no tests/", "lint-only", {"pyproject.toml"}, "has no tests/ directory"),
            (
                "no Python under tests/",
                "lint-only",
                {"pyproject.toml", "tests/README.md"},
                "has no Python files under tests/",
            ),
            (
                "no manifest",
                "unsupported",
                {"pyproject.toml", "tests/test_a.py"},
                "cannot install its dependencies",
            ),
        ):
            with self.subTest(label):
                code, stdout, _ = self.run_python_tests_step(kind, tree, declared=True)
                self.assertEqual(1, code)
                self.assertIn(message, stdout)
        for status, explained in ((5, True), (1, False)):
            with self.subTest(f"unittest exit {status}"):
                code, stdout, _ = self.run_python_tests_step(
                    "lint-only",
                    {"pyproject.toml", "tests/test_a.py"},
                    declared=True,
                    extra_env={"UNITTEST_EXIT": str(status)},
                )
                self.assertEqual(status, code)
                self.assertEqual(explained, "unittest found no tests" in stdout)

    def test_validator_python_leg_reaches_a_pip_dependency_repo(self) -> None:
        """WORKFLOW.md D1.6 owes coverage to every Python directory with tests, uv-managed or not.

        Gating the leg on `uv.lock` alone skipped a pip/requirements repo that has tests, so it
        collected no coverage and never reached the missing-report failure either.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test"]

        # Every Python step keys on the resolved directories rather than on a root file, or a nested project is skipped.
        self.assertNotIn("hashFiles('pyproject.toml')", job)
        self.assertEqual(2, job.count("if: steps.python.outputs.any == 'true'"))
        self.assertIn("if: steps.python-tests.outputs.files != ''", job)

        # The undeclared root's skip still sets uv up, and an empty cache must not fail the job at post-job save.
        self.assertIn("          ignore-nothing-to-cache: true\n", job)

        # Each dependency shape reaches its own runner, the lint-only one included.
        for arm in ("              uv)\n", "              pip)\n", "              lint-only)\n"):
            self.assertIn(arm, job)
        self.assertIn('uvx "${extra[@]}" coverage@latest run -m unittest discover -s tests', job)
        self.assertIn("--with-requirements tests/requirements.txt", job)
        self.assertIn("has no Python files under tests/", job)
        self.assertIn("cannot install its dependencies", job)

        # The directory list is each loop's stdin, so a child left reading it swallows the directories after it.
        children = [
            line for line in workflow.splitlines() if line.lstrip().startswith(('(cd "$dir"', ") "))
        ]
        self.assertTrue(children)
        for line in children:
            self.assertTrue(line.endswith("< /dev/null"), line)

        # The guard admitting a pip repo is only half of it: the steps must install and run without a lockfile.
        self.assertIn('requirement_args+=(-r "$file")', job)
        self.assertIn('uv pip install "${requirement_args[@]}"', job)
        self.assertIn(".venv/bin/python -m pytest --cov-report=xml", job)

        # One resolve over every requirements file, never one install per file.
        # The glob sorts the base file last, so a per-file install lets its pins downgrade what the test-requirements file just resolved.
        self.assertNotIn('uv pip install -r "$file"', job)

        # The lockfile branch installs the project itself, so the pip branch owes the same.
        # Without it a src-layout repo fails collection on its own package instead of running its tests.
        self.assertIn("uv pip install -e .", job)
        self.assertIn('"project" not in tomllib.load', job)

    def test_validator_pre_test_hook_runs_before_the_dotnet_tests(self) -> None:
        """A caller's system tools reach the runner before the .NET tests, and only where it carries the hook.

        The job runs only where the entry job found a test project, so no step repeats that test.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test-dotnet"]
        self.assertEqual(
            "${{ needs.test-matrix.outputs.dotnet-tests == 'true' }}",
            yaml_value(job, "unit-test-dotnet", "if"),
        )
        entry = yaml_step(job_texts(workflow)["test-matrix"], "Build unit-test matrix step")
        self.assertEqual(
            "${{ hashFiles('**/*Tests*.csproj') != '' }}",
            yaml_value(entry, "env", "DOTNET_TESTS"),
        )
        self.assertNotIn("Tests*.csproj') != ''", job)
        order = [
            job.index("name: Checkout code step"),
            job.index("name: Run caller pre-test hook step"),
            job.index("name: Setup .NET SDK step"),
            job.index("name: Run unit tests step"),
        ]
        self.assertEqual(sorted(order), order)
        hook = job.split("- name: Run caller pre-test hook step\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(
            hook,
            "        if: hashFiles('.github/actions/pre-test/action.yml') != ''\n"
            "        uses: ./.github/actions/pre-test",
        )

    def test_validator_test_matrix_hook_runs_between_install_and_pytest(self) -> None:
        """A dependency-version leg overrides installed versions after the base install and before pytest."""
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test"]

        order = [
            job.index("name: Check caller install-test-deps hook step"),
            job.index("name: Install Python dependencies step"),
            job.index("uses: ./.github/actions/install-test-deps"),
            job.index("name: Run Python tests step"),
        ]
        self.assertEqual(sorted(order), order)

        self.assertIn("is set but .github/actions/install-test-deps/action.yml is missing", job)
        self.assertIn("leg: ${{ toJSON(matrix) }}", job)

        self.assertIn("uv run --no-sync pytest --cov-report=xml", job)

        gate = "needs.test-matrix.outputs.legs == 'true'"
        for name in (
            "Check caller install-test-deps hook step",
            "Install Python dependencies step",
        ):
            step = job.split(f"- name: {name}\n", 1)[1].split("\n\n", 1)[0]
            self.assertIn(
                f"        if: ${{{{ {gate} }}}}\n"
                if name.startswith("Check")
                else f"        if: ${{{{ steps.python.outputs.any == 'true' && {gate} }}}}\n",
                step,
            )
        install = job.split("- name: Install Python dependencies step\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("              uv) uv sync --all-groups --frozen ;;\n", install)
        self.assertIn("              pip) install_requirements ;;\n", install)
        self.assertIn("          PYTHON_PROJECTS: ${{ steps.python.outputs.projects }}\n", install)
        self.assertIn("uv pip install -e .", install)
        self.assertIn('requirement_args+=(-r "$file")', install)
        self.assertIn('uv pip install "${requirement_args[@]}"', install)
        self.assertIn('if [ "$DECLARED" != "true" ] && [ ! -d "$dir/tests" ]; then', install)
        self.assertNotIn("PIP_PYTHON", install)
        hook = job.split("- name: Run caller install-test-deps hook step\n", 1)[1].split("\n\n", 1)[
            0
        ]
        self.assertTrue(
            hook.endswith("          directories: ${{ steps.python.outputs.projects }}")
        )
        self.assertIn(
            f"        if: ${{{{ steps.python.outputs.any == 'true' && {gate} }}}}\n", hook
        )
        self.assertIn(f"          HOOK_LEG: ${{{{ {gate} }}}}\n", job)
        self.assertIn(
            'if [ "${HOOK_LEG:-false}" = "true" ]; then\n                  uv run --no-sync', job
        )
        self.assertIn(
            'if [ "${HOOK_LEG:-false}" != "true" ]; then\n                  install_requirements',
            job,
        )

    @unittest.skipUnless(shutil.which("jq"), "runs the check's own jq program")
    def test_validator_test_matrix_check_rejects_each_malformed_shape(self) -> None:
        """The check runs before the matrix expands, so a bad value fails there with a named cause."""
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        self.assertIn("    needs: test-matrix\n", job_texts(workflow)["unit-test"])
        check = job_texts(workflow)["test-matrix"]
        self.assertIn("      legs: ${{ steps.check.outputs.legs }}\n", check)
        match = re.search(r"jq -e -s '\n(.*?)\n +' \"\$resolved\"", check, re.DOTALL)
        assert match is not None
        program = match.group(1)

        def accepted(value: str) -> bool:
            result = run(
                ["jq", "-e", "-s", program],
                input=value,
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
            )
            return result.returncode == 0

        self.assertTrue(accepted('[{"label": "a", "python-version": "3.14"}, {"label": "b"}]'))
        self.assertTrue(accepted(json.dumps([{"label": "x" * 38}])))
        rejected = {
            "two concatenated values": '[{"label": "a"}] [{"label": "b"}]',
            "empty array": "[]",
            "not an array": "{}",
            "non-object entry": "[1]",
            "missing label": "[{}]",
            "non-string label": '[{"label": 1}]',
            "duplicate label": '[{"label": "a"}, {"label": "a"}]',
            "label with a space": '[{"label": "a b"}]',
            "label over the flag length": json.dumps([{"label": "x" * 39}]),
            "label with a trailing newline": '[{"label": "a\\n"}]',
            "unquoted python-version": '[{"label": "a", "python-version": 3.1}]',
            "blank python-version": '[{"label": "a", "python-version": " "}]',
        }
        for label, value in rejected.items():
            with self.subTest(label):
                self.assertFalse(accepted(value))

    @unittest.skipUnless(
        shutil.which("jq") and os.name == "posix",
        "runs the step's own script, which reads the file through jq",
    )
    def test_validator_test_matrix_file_takes_the_inline_input_checks(self) -> None:
        """A matrix file runs through the same check and build as the inline input, or fails naming its path.

        The step's whole script is run, then the build step's, so the file reaches the matrix the
        way a caller's run reaches it. Each refusal is asserted to leave no legs output behind.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["test-matrix"]

        # A file needs the whole tree, and it has to be there before the check reads it.
        # The job also reads the tree for its test projects and Python directories, so the checkout is whole and unconditional.
        checkout = yaml_step(job, "Checkout code step")
        self.assertIsNone(yaml_value(checkout, "if"))
        self.assertIsNone(yaml_value(checkout, "with", "sparse-checkout"))
        self.assertEqual(yaml_value(checkout, "with", "persist-credentials"), "false")
        steps: list[str] = re.findall(r"(?m)^      - name: (.*)$", job)
        self.assertLess(
            steps.index("Checkout code step"), steps.index("Validate test-matrix input step")
        )
        self.assertNotIn(
            "        if:", yaml_step(job, "Validate test-matrix input step").split("run: |", 1)[0]
        )

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        check = step_script_text(job, "Validate test-matrix input step")
        build = step_script_text(job, "Build unit-test matrix step")
        workspace = root / "workspace"
        (workspace / "ci").mkdir(parents=True)
        legs = [{"label": "minimum", "lib": "1.0.0"}, {"label": "latest", "lib": "2.0.0"}]
        (workspace / "ci/legs.json").write_text(json.dumps(legs, indent=2), encoding="utf-8")
        dupes = [{"label": "a"}, {"label": "a"}]
        (workspace / "ci/dupes.json").write_text(json.dumps(dupes, indent=2), encoding="utf-8")
        (workspace / "ci/broken.json").write_text('[{"label": "a"', encoding="utf-8")

        temp = root / "runner-temp"
        temp.mkdir()

        def step(script: str, **env: str) -> tuple[int, str, str]:
            """Run one step's script, asserting that it leaves nothing in runner-temp."""
            code, stdout, stderr, written = run_step_script(
                script,
                workspace,
                {
                    "RUNNER_TEMP": str(temp),
                    "TEST_MATRIX": "",
                    "TEST_MATRIX_FILE": "",
                    "PYTHON_VERSIONS": '["3.13"]',
                    "DOTNET_LINES": '["10.0", "9.0"]',
                    "DOTNET_TESTS": "true",
                    **env,
                },
            )
            self.assertEqual([], list(temp.iterdir()), "the step left a temporary file")
            return code, stdout + stderr, written

        def built(**env: str) -> object:
            """The matrix the build step writes after a passing check, with the check's outputs."""
            status, log, output = step(check, **env)
            self.assertEqual(0, status, log)
            written = dict(line.split("=", 1) for line in output.splitlines())
            status, log, lines = step(
                build, LEGS=written["legs"], LEGS_MATRIX=written.get("matrix", "")
            )
            self.assertEqual(0, status, log)
            matrix, versions, dotnet_matrix, dotnet_tests = lines.splitlines()
            self.assertEqual('versions=["3.13"]', versions)
            self.assertEqual('dotnet-matrix={"dotnet-version":["10.0","9.0"]}', dotnet_matrix)
            self.assertEqual("dotnet-tests=true", dotnet_tests)
            return json.loads(matrix.removeprefix("matrix="))

        # Each input builds the legs it holds, the inline one differing so a stale resolved file cannot pass for it.
        self.assertEqual({"include": legs}, built(TEST_MATRIX_FILE="ci/legs.json"))
        self.assertEqual({"include": legs[::-1]}, built(TEST_MATRIX=json.dumps(legs[::-1])))
        self.assertEqual({"python-version": ["3.13"]}, built())

        refused = {
            "both inputs set": (
                {"TEST_MATRIX": json.dumps(legs), "TEST_MATRIX_FILE": "ci/legs.json"},
                "Set at most one of the test-matrix and test-matrix-file inputs",
            ),
            "a refused inline value": (
                {"TEST_MATRIX": json.dumps(dupes)},
                "::error::The test-matrix input must be",
            ),
            "a missing file": ({"TEST_MATRIX_FILE": "ci/absent.json"}, "ci/absent.json"),
            "a directory": ({"TEST_MATRIX_FILE": "ci"}, "The file ci that"),
            "a duplicate label": ({"TEST_MATRIX_FILE": "ci/dupes.json"}, "ci/dupes.json"),
            "content that is not JSON": ({"TEST_MATRIX_FILE": "ci/broken.json"}, "ci/broken.json"),
        }
        for label, (env, named) in refused.items():
            with self.subTest(label):
                status, log, output = step(check, **env)
                self.assertEqual(1, status, log)
                self.assertRegex(log, r"(?m)^::error::")
                self.assertIn(named, log)
                self.assertEqual("", output)

        # A refused file is quoted back whole, so a pretty-printed one reaches the annotation encoded as one line.
        status, log, _ = step(check, TEST_MATRIX_FILE="ci/dupes.json")
        self.assertEqual(1, status)
        self.assertEqual(1, len(log.splitlines()), log)
        self.assertIn("got: [%0A", log)

    def test_validator_pytest_leg_fans_out_over_every_named_interpreter(self) -> None:
        """A pinned interpreter drops an adopter's other legs with nothing failing or warning.

        The required check goes green on the one version the task ran while the repository goes on
        claiming the rest. The fan-out is therefore asserted here rather than left to be read by eye.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test"]

        # Empty is the default, so a caller naming nothing runs the line its own .python-version selects.
        declaration = workflow.split("      python-versions:\n", 1)[1].split("\n    secrets:", 1)[0]
        self.assertRegex(declaration, r"(?m)^        default: ''$")

        # An explicit name: is used verbatim rather than falling back to a matrix-suffixed default.
        # Without the interpolation every leg renders one indistinguishable check name.
        self.assertIn(
            "    name: Unit test job (${{ matrix.label || format('Python {0}', matrix.python-version) }})\n",
            job,
        )

        # The matrix comes from the test-matrix job's output and the uv setup reads the matrix, so no literal survives between them.
        self.assertIn("      matrix: ${{ fromJSON(needs.test-matrix.outputs.matrix) }}\n", job)
        self.assertIn(
            "          python-version: ${{ matrix.python-version || fromJSON(needs.test-matrix.outputs.versions)[0] }}\n",
            job,
        )
        self.assertNotIn('python-version: "', job)
        builder = job_texts(workflow)["test-matrix"]
        self.assertIn("    outputs:\n      matrix: ${{ steps.build.outputs.matrix }}\n", builder)
        self.assertIn("        id: build\n", builder)
        self.assertEqual(
            "${{ steps.check.outputs.matrix }}",
            yaml_value(yaml_step(builder, "Build unit-test matrix step"), "env", "LEGS_MATRIX"),
        )
        self.assertIn("'{\"python-version\": $versions}'", builder)
        self.assertIn('jq -e -s \'length == 1 and (.[0] | type == "array"', builder)

        # One interpreter failing must not cancel the others, which is what a second leg is run to learn.
        self.assertIn("      fail-fast: false\n", job)

        # Without a flag naming its leg, each upload merges into one number that hides which leg it came from.
        self.assertIn("          flags: python-${{ matrix.label || matrix.python-version }}\n", job)

    def test_validator_dotnet_upload_carries_a_fixed_flag(self) -> None:
        """A path filter cannot tell the .NET upload from a Python leg's upload where their paths overlap.

        The .NET upload therefore carries the fixed dotnet flag in every leg, so a caller can name it, and a per-line flag beside it.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test-dotnet"]
        upload = yaml_step(job, "Upload coverage to Codecov step")
        self.assertEqual(
            yaml_value(upload, "with", "flags"), "dotnet,dotnet-${{ matrix.dotnet-version }}"
        )

    def test_validator_checks_out_the_triggering_commit(self) -> None:
        """A ref: on any checkout moves the gate off the commit a publisher releases.

        A bare checkout of the workflow repository fetches github.sha, and a reusable workflow reads
        its caller's github context. The bare form is therefore what validates the exact commit a
        publisher pins. No step in the task carries a ref: at all. That is asserted file-wide over
        block, flow, and quoted keys, so no step shape or mapping style carries one past the check.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        self.assertIn("actions/checkout@", workflow)
        self.assertNotRegex(workflow, r"(?m)(^[ \t-]*|[{,][ \t]*)[\"']?ref[\"']?[ \t]*:")

    def test_validator_runs_each_dotnet_line_and_python_line_as_its_own_leg(self) -> None:
        """WORKFLOW.md D1.9: a .NET line is a leg of its own, and the Python job carries no .NET step."""
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        python_job = job_texts(workflow)["unit-test"]
        dotnet_job = job_texts(workflow)["unit-test-dotnet"]
        builder = job_texts(workflow)["test-matrix"]

        # The name carries the line, so a failing framework reads from the check list.
        self.assertIn("    name: Unit test job (.NET ${{ matrix.dotnet-version }})\n", dotnet_job)
        self.assertIn("    needs: test-matrix\n", dotnet_job)
        self.assertIn("      fail-fast: false\n", dotnet_job)
        self.assertIn(
            "      matrix: ${{ fromJSON(needs.test-matrix.outputs.dotnet-matrix) }}\n", dotnet_job
        )
        self.assertIn(
            "    if: ${{ needs.test-matrix.outputs.dotnet-tests == 'true' }}\n", dotnet_job
        )
        self.assertIn("      contents: read\n", dotnet_job)

        # Each invocation names its framework, and the value reaches the script through env.
        script = step_script_text(dotnet_job, "Run unit tests step")
        invocations = [
            line
            for line in script.splitlines()
            if re.match(r"\s*(?:\S.*\s)?dotnet test ", line) and not line.lstrip().startswith("#")
        ]
        self.assertEqual(1, len(invocations))
        self.assertEqual(1, script.count('dotnet test --framework "net$DOTNET_VERSION" '))
        run_step = yaml_step(dotnet_job, "Run unit tests step")
        self.assertEqual(
            "${{ matrix.dotnet-version }}", yaml_value(run_step, "env", "DOTNET_VERSION")
        )
        self.assertNotIn("matrix.dotnet-version", script)
        self.assertIn("wrote no non-empty Cobertura report", script)

        # The SDK still installs every listed line, and the upload names the line beside the fixed flag.
        setup = yaml_step(dotnet_job, "Setup .NET SDK step")
        self.assertEqual("${{ inputs.dotnet-versions }}", yaml_value(setup, "with", "versions"))
        self.assertEqual(
            "dotnet,dotnet-${{ matrix.dotnet-version }}",
            yaml_value(yaml_step(dotnet_job, "Upload coverage to Codecov step"), "with", "flags"),
        )
        self.assertIn("name: Checkout code step", dotnet_job)

        # The Python job holds no .NET step and skips when no Python directory resolves.
        for needle in (
            "Setup .NET SDK step",
            "Resolve .NET workspaces step",
            "Run unit tests step",
            "Run caller pre-test hook step",
            "Tests*.csproj",
            "dotnet test",
            "actions/dotnet-sdk",
        ):
            self.assertNotIn(needle, python_job)
        self.assertIn("    if: ${{ needs.test-matrix.outputs.python-any == 'true' }}\n", python_job)
        self.assertIn("python-any: ${{ steps.python-directories.outputs.any }}", builder)
        self.assertIn("dotnet-matrix: ${{ steps.build.outputs.dotnet-matrix }}", builder)
        self.assertIn("dotnet-tests: ${{ steps.build.outputs.dotnet-tests }}", builder)
        build = yaml_step(builder, "Build unit-test matrix step")
        self.assertEqual(
            "${{ steps.dotnet-sdk.outputs.lines }}", yaml_value(build, "env", "DOTNET_LINES")
        )
        self.assertEqual(
            "${{ hashFiles('**/*Tests*.csproj') != '' }}", yaml_value(build, "env", "DOTNET_TESTS")
        )
        sdk = yaml_step(builder, "Validate dotnet-versions input step")
        self.assertEqual("dotnet-sdk", yaml_value(sdk, "id"))
        resolve = yaml_step(builder, "Resolve Python directories step")
        self.assertEqual("$/.github/actions/python-directories", yaml_value(resolve, "uses"))
        self.assertEqual(
            "${{ inputs.python-directories }}", yaml_value(resolve, "with", "directories")
        )

    @unittest.skipUnless(
        shutil.which("bash") and shutil.which("git") and shutil.which("jq") and os.name == "posix",
        "the step runs under bash against a stand-in dotnet that only a POSIX host can execute",
    )
    def test_validator_dotnet_leg_fails_when_no_report_was_written(self) -> None:
        """The best-effort upload reads an empty directory exactly as it reads a healthy run.

        The step's whole script is run against a stand-in dotnet, since a presence check on the
        assertion would stay green if its condition were inverted. Every case starts from a tree
        already holding a renamed report, which is what a committed one looks like. A check that
        counted it would therefore pass a run that measured nothing.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test-dotnet"]
        marker = "      - name: Run unit tests step\n"
        self.assertIn(marker, job)
        script = step_script_text(job, "Run unit tests step")

        writers = {
            "report": 'mkdir -p ./coverage && echo "<coverage/>" > "./coverage/0f1e2d3c.cobertura.xml"',
            "empty report": 'mkdir -p ./coverage && : > "./coverage/0f1e2d3c.cobertura.xml"',
            "nothing": "mkdir -p ./coverage",
            "no directory": ":",
        }
        expected = {"report": 0, "empty report": 1, "nothing": 1, "no directory": 1}
        for case, writer in writers.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                scratch = Path(directory)
                env = dotnet_tree(
                    scratch,
                    {"AppTests.csproj": "net10.0"},
                    writer,
                    {"coverage/coverage-committed.cobertura.xml": "<coverage/>"},
                )
                env |= {"DOTNET_VERSION": "10.0", "DOTNET_TEST_EXCLUDE": "[]"}
                code, output, _ = run_dotnet_step(script, scratch, env)
                self.assertEqual(expected[case], code, output)
                if expected[case]:
                    self.assertIn("::error::", output)
                else:
                    report = scratch / "work/coverage/coverage-0f1e2d3c.cobertura.xml"
                    self.assertTrue(report.exists())

    @unittest.skipUnless(
        shutil.which("git") and shutil.which("bash") and shutil.which("jq") and os.name == "posix",
        "the action reads the tracked tree with git, and the steps run under bash against a stand-in dotnet",
    )
    def test_validator_dotnet_steps_run_once_per_workspace(self) -> None:
        """The style step keeps the bare call only at a root holding exactly one solution or project.

        Every other tree gets each tracked solution, or each project, named instead. The unit-test
        step never keeps it, since each test project is read for the line it declares. A root holding
        several never takes a nested solution. It names its own solutions, or the projects where it
        holds none, so a nested one never hides the root's projects. Each job's
        resolver step is read from the workflow with the inputs it passes, and its output feeds that
        job's dotnet step. So a job passing the wrong input, or reading another step's output, fails
        here as a workflow edit would on a runner. The output reaches the step as the runner hands a
        multiline output over, without its last newline.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        lint = job_texts(workflow)["lint"]
        unit = job_texts(workflow)["unit-test-dotnet"]
        action = (REPO / ".github/actions/dotnet-workspaces/action.yml").read_text(encoding="utf-8")
        resolver = step_script_text(action, "Resolve .NET workspaces step")
        self.assertNotIn("dotnet_workspaces", workflow)

        def wiring(job: str, consumer: str) -> tuple[str, dict[str, str]]:
            """The consumer's script and the inputs its job passes the resolver, held to one wiring.

            The two share one condition, since a resolver skipped where its consumer runs leaves the
            list empty, which is the style step's bare call.
            """
            resolve = yaml_step(job, "Resolve .NET workspaces step")
            self.assertEqual(yaml_value(resolve, "uses"), "$/.github/actions/dotnet-workspaces")
            step = yaml_step(job, consumer)
            self.assertEqual(yaml_value(resolve, "if"), yaml_value(step, "if"))
            step_id = yaml_value(resolve, "id")
            self.assertEqual(
                yaml_value(step, "env", "WORKSPACES"),
                f"${{{{ steps.{step_id}.outputs.workspaces }}}}",
            )
            inputs = {}
            for key in ("projects", "solutions"):
                value = yaml_value(resolve, "with", key)
                if value is not None:
                    inputs[key.upper()] = value.strip("'")
            for key in ("projects", "solutions"):
                default = yaml_value(action, "inputs", key, "default")
                if key.upper() not in inputs and default is not None:
                    inputs[key.upper()] = default.strip("'")
            return step_script_text(job, consumer), inputs

        style, style_inputs = wiring(lint, "Check C# style step")
        tests = step_script_text(unit, "Run unit tests step")
        self.assertNotIn("dotnet-workspaces", unit)
        self.assertNotIn("WORKSPACES", tests)
        flags = "--coverage --coverage-output-format cobertura --results-directory ./coverage"
        bare_style = ["format style --verify-no-changes --severity=info --verbosity=detailed"]

        def named_style(*workspaces: str) -> list[str]:
            return [
                f"format style {w} --verify-no-changes --severity=info --verbosity=detailed"
                for w in workspaces
            ]

        trees = {
            "a root solution": (
                ["App.sln", "src/Lib/Lib.csproj", "tests/LibTests/LibTests.csproj"],
                bare_style,
                [f"test --framework net10.0 --project tests/LibTests/LibTests.csproj {flags}"],
            ),
            "a root project": (
                ["App.csproj", "tests/AppTests/AppTests.csproj"],
                bare_style,
                [f"test --framework net10.0 --project tests/AppTests/AppTests.csproj {flags}"],
            ),
            "solutions below the root": (
                [
                    "src/App.sln",
                    "tools/Tool.slnx",
                    "src/Lib/Lib.csproj",
                    "src/LibTests/LibTests.csproj",
                ],
                named_style("src/App.sln", "tools/Tool.slnx"),
                [f"test --framework net10.0 --project src/LibTests/LibTests.csproj {flags}"],
            ),
            "projects and no solution": (
                ["FindInFile/FindInFile.csproj", "FindInFileTests/FindInFileTests.csproj"],
                named_style(
                    "FindInFile/FindInFile.csproj", "FindInFileTests/FindInFileTests.csproj"
                ),
                [
                    f"test --framework net10.0 --project FindInFileTests/FindInFileTests.csproj {flags}"
                ],
            ),
            "a root .sln beside the .slnx dotnet sln migrate writes": (
                ["App.sln", "App.slnx", "src/Lib/Lib.csproj", "tests/LibTests/LibTests.csproj"],
                named_style("App.sln", "App.slnx"),
                [f"test --framework net10.0 --project tests/LibTests/LibTests.csproj {flags}"],
            ),
            "a root solution beside a root project": (
                ["App.slnx", "Tool.csproj", "tests/AppTests/AppTests.csproj"],
                named_style("App.slnx"),
                [f"test --framework net10.0 --project tests/AppTests/AppTests.csproj {flags}"],
            ),
            "two root projects": (
                ["App.csproj", "AppTests.csproj"],
                named_style("App.csproj", "AppTests.csproj"),
                [f"test --framework net10.0 --project AppTests.csproj {flags}"],
            ),
            "two root projects beside a nested solution": (
                ["App.csproj", "AppTests.csproj", "sub/Tool.sln", "sub/Tool.csproj"],
                named_style("App.csproj", "AppTests.csproj", "sub/Tool.csproj"),
                [f"test --framework net10.0 --project AppTests.csproj {flags}"],
            ),
            "projects whose names git quotes": (
                ['Q"/Q"Tests.csproj', "T\tab/T\tab.csproj", "\u00dc/\u00dc.csproj"],
                named_style('Q"/Q"Tests.csproj', "T\tab/T\tab.csproj", "\u00dc/\u00dc.csproj"),
                [f'test --framework net10.0 --project Q"/Q"Tests.csproj {flags}'],
            ),
            "two root solutions beside a nested solution": (
                ["App.sln", "App.slnx", "sub/Tool.sln", "tests/AppTests/AppTests.csproj"],
                named_style("App.sln", "App.slnx"),
                [f"test --framework net10.0 --project tests/AppTests/AppTests.csproj {flags}"],
            ),
        }
        steps = ((style, style_inputs, 1), (tests, None, 2))
        for label, (tracked, want_style, want_tests) in trees.items():
            for (script, inputs, which), want in zip(steps, (want_style, want_tests), strict=True):
                with (
                    self.subTest(label, step=which),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    scratch = Path(directory)
                    env = dotnet_tree(scratch, dict.fromkeys(tracked, ""))
                    env |= {"WORKSPACES": "", "DOTNET_VERSION": "10.0", "DOTNET_TEST_EXCLUDE": "[]"}
                    if inputs is not None:
                        code, stdout, stderr, written = run_step_script(
                            resolver,
                            scratch / "work",
                            inputs,
                            scratch=scratch,
                            base=without_git_location(),
                        )
                        self.assertEqual(0, code, stdout + stderr)
                        match = re.fullmatch(r"workspaces<<(\S+)\n((?:.+\n)*)\1\n", written)
                        self.assertIsNotNone(match, written)
                        assert match is not None
                        env["WORKSPACES"] = match.group(2).removesuffix("\n")
                    code, output, ran = run_dotnet_step(script, scratch, env)
                    self.assertEqual(0, code, output)
                    self.assertEqual(want, ran)

    @unittest.skipUnless(
        shutil.which("git") and shutil.which("bash") and os.name == "posix",
        "the action reads the tracked tree with git under bash, and a name holding a line break needs POSIX",
    )
    def test_dotnet_workspaces_refuses_a_name_holding_a_line_break(self) -> None:
        """The action's output carries one path per line, so a name holding a line break fails the step.

        The annotation names the path in the workflow command encoding, and the output stays unwritten.
        """
        action = (REPO / ".github/actions/dotnet-workspaces/action.yml").read_text(encoding="utf-8")
        resolver = step_script_text(action, "Resolve .NET workspaces step")
        names = {
            "a line feed": ("Line%\nFeed/Line.csproj", "Line%25%0AFeed/Line.csproj"),
            "a carriage return": ("Carriage\rReturn/Car.csproj", "Carriage%0DReturn/Car.csproj"),
        }
        for label, (name, encoded) in names.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as directory:
                scratch = Path(directory)
                work = scratch / "work"
                for path in ("App/App.csproj", name):
                    (work / path).parent.mkdir(parents=True, exist_ok=True)
                    (work / path).write_text("", encoding="utf-8")
                for command in (["git", "init", "-q"], ["git", "add", "."]):
                    run(command, cwd=work, env=without_git_location(), check=True, timeout=60)
                code, stdout, stderr, written = run_step_script(
                    resolver,
                    work,
                    {"PROJECTS": ":(glob)**/*.csproj", "SOLUTIONS": "true"},
                    scratch=scratch,
                    base=without_git_location(),
                )
                self.assertEqual(1, code, stdout + stderr)
                self.assertIn(f"::error::The tracked path {encoded} holds a line break", stdout)
                self.assertEqual("", written)

    @unittest.skipUnless(shutil.which("git"), "the action reads the tracked tree with git")
    def test_dotnet_workspaces_fails_where_git_cannot_list(self) -> None:
        """A listing git fails to produce fails the step, rather than reading as a tree holding nothing."""
        action = (REPO / ".github/actions/dotnet-workspaces/action.yml").read_text(encoding="utf-8")
        resolver = step_script_text(action, "Resolve .NET workspaces step")
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            code, stdout, stderr, written = run_step_script(
                resolver,
                scratch,
                {
                    "PROJECTS": ":(glob)**/*.csproj",
                    "SOLUTIONS": "true",
                    "GIT_DIR": str(scratch / "absent"),
                },
                base=without_git_location(),
            )
            self.assertNotEqual(0, code, stdout + stderr)
            self.assertEqual("", written)

    @unittest.skipUnless(
        shutil.which("git") and shutil.which("bash") and shutil.which("jq") and os.name == "posix",
        "the steps read the tracked tree with git under bash, and these names need a POSIX file system",
    )
    def test_validator_lint_steps_name_each_script_by_its_tracked_name(self) -> None:
        """The shell and PowerShell lint steps hand each linter the real name of every tracked script.

        Git quotes a name holding a non-ASCII byte, a double quote, a backslash, or a tab on a line read.
        Each step runs against a stand-in docker that logs its arguments, so a quoted spelling fails here.
        Where pwsh is present, the PowerShell step's own decoding line reads back the list it passed.
        Its whole analyzer script then runs against a stand-in resolving each path as PowerShell does, wildcards included.
        A name holding a backslash, which PowerShell reads as a separator on Linux, fails that script by name.
        Every other name is still analyzed.
        A list git or jq fails to produce fails the step before any linter starts.
        """
        lint = job_texts(
            (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        )["lint"]
        stems = ("\u00dcnicode", "Tab\there", 'Quote"d', "Back\\slash", "-dash", "sp ace", "B[1]r")
        shell = sorted((f"{stem}.sh" for stem in stems), key=str.encode)
        powershell = sorted((f"{stem}.ps1" for stem in stems), key=str.encode)
        bare = "T\u00f6\tol"
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            bin_dir, work, log = scratch / "bin", scratch / "work", scratch / "log"
            bin_dir.mkdir()
            work.mkdir()
            docker = bin_dir / "docker"
            docker.write_text(
                '#!/usr/bin/env bash\nprintf \'%s\\0\' "$@" "<end>" >> "$STUB_LOG"\n',
                encoding="utf-8",
            )
            docker.chmod(0o755)
            puller = scratch / "docker_lint.py"
            puller.write_text("", encoding="utf-8")
            for name in [*shell, *powershell]:
                (work / name).write_text("", encoding="utf-8")
            (work / bare).write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            for command in (["git", "init", "-q"], ["git", "add", "."]):
                run(command, cwd=work, env=without_git_location(), check=True, timeout=60)
            env = {
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
                "STUB_LOG": str(log),
                "DOCKER_LINT": str(puller),
                "SHELLCHECK_IMAGE": "shellcheck",
                "SHFMT_IMAGE": "shfmt",
                "POWERSHELL_IMAGE": "powershell",
            }

            def calls(step: str) -> list[list[str]]:
                log.write_text("", encoding="utf-8")
                code, stdout, stderr, _ = run_step_script(
                    step_script_text(lint, step),
                    work,
                    env,
                    scratch=scratch,
                    base=without_git_location(),
                )
                self.assertEqual(0, code, stdout + stderr)
                logged: list[list[str]] = [[]]
                for token in log.read_text(encoding="utf-8").split("\0")[:-1]:
                    if token == "<end>":
                        logged.append([])
                    else:
                        logged[-1].append(token)
                return logged[:-1]

            checks = calls("Check shell scripts step")
            self.assertEqual(2, len(checks), checks)
            for call in checks:
                self.assertEqual([*shell, bare], call[call.index("--") + 1 :])

            (analyze,) = calls("Check PowerShell scripts step")
            listed = analyze[analyze.index("-e") + 1].removeprefix("PS_SCRIPTS=")
            self.assertEqual(powershell, json.loads(listed))
            pwsh = shutil.which("pwsh")
            if pwsh is not None:
                analyzer = analyze[analyze.index("-Command") + 1]
                decode = next(
                    line.strip()
                    for line in analyzer.splitlines()
                    if line.strip().startswith("$files =")
                )
                result = run(
                    [
                        pwsh,
                        "-NoProfile",
                        "-Command",
                        f"{decode}; foreach ($file in $files) {{ [Console]::Out.Write($file + [char]0) }}",
                    ],
                    env={**os.environ, "PS_SCRIPTS": listed},
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                    timeout=120,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(powershell, result.stdout.split("\0")[:-1])
                stand_ins = (
                    "function Set-PSRepository { }; function Install-Module { }; "
                    "function Import-Module { }; "
                    "function Invoke-ScriptAnalyzer { [CmdletBinding()] "
                    "param([string]$Path, [string]$Settings) $item = Get-Item -Path $Path; "
                    "[IO.File]::AppendAllText($env:ANALYZED, $item.Name + [char]0) }; "
                )
                analyzed = scratch / "analyzed"

                def analyze_with(listing: str) -> tuple[int, str, list[str]]:
                    analyzed.write_text("", encoding="utf-8")
                    result = run(
                        [pwsh, "-NoProfile", "-Command", stand_ins + analyzer],
                        cwd=work,
                        env={**os.environ, "PS_SCRIPTS": listing, "ANALYZED": str(analyzed)},
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        check=False,
                        timeout=120,
                    )
                    names = analyzed.read_text(encoding="utf-8").split("\0")[:-1]
                    return result.returncode, result.stdout + result.stderr, names

                unread = "Back\\slash.ps1"
                resolvable = [name for name in powershell if name != unread]
                code, output, names = analyze_with(json.dumps(resolvable))
                self.assertEqual(0, code, output)
                self.assertEqual(resolvable, names)
                self.assertEqual("no findings", output.splitlines()[-1], output)
                code, output, names = analyze_with(listed)
                self.assertEqual(1, code, output)
                self.assertEqual(resolvable, names)
                self.assertIn(f"::error::PSScriptAnalyzer could not analyze {unread}: ", output)
                self.assertNotIn("no findings", output)

            steps = ("Check shell scripts step", "Check PowerShell scripts step")
            failing = scratch / "failing"
            failing.mkdir()
            (failing / "jq").write_text("#!/usr/bin/env bash\nexit 3\n", encoding="utf-8")
            (failing / "jq").chmod(0o755)
            failures = {
                "git cannot list": ({"GIT_DIR": str(scratch / "absent")}, steps),
                "jq cannot encode the list": (
                    {"PATH": f"{failing}{os.pathsep}{env['PATH']}"},
                    ("Check PowerShell scripts step",),
                ),
            }
            for label, (broken, reached) in failures.items():
                for step in reached:
                    with self.subTest(label, step=step):
                        log.write_text("", encoding="utf-8")
                        code, stdout, stderr, _ = run_step_script(
                            step_script_text(lint, step),
                            work,
                            {**env, **broken},
                            scratch=scratch,
                            base=without_git_location(),
                        )
                        self.assertNotEqual(0, code, stdout + stderr)
                        self.assertEqual("", log.read_text(encoding="utf-8"))

    def test_validator_style_step_restores_a_windows_desktop_project(self) -> None:
        """WORKFLOW.md D1.2: the lint job still covers a project the .NET legs skip, a Windows-only one included.

        On a Linux host, restoring a Windows desktop project fails NETSDK1100 unless MSBuild reads
        EnableWindowsTargeting. So the step's own script runs against the real SDK there, once with
        the environment its YAML declares and once without that variable.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        lint = job_texts(workflow)["lint"]
        step = yaml_step(lint, "Check C# style step")
        self.assertEqual("'true'", yaml_value(step, "env", "EnableWindowsTargeting"))
        script = step_script_text(lint, "Check C# style step")
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            env, major = dotnet_fixture_env(scratch)
            env.pop("EnableWindowsTargeting", None)
            work = scratch / "work"
            work.mkdir()
            (work / "WinTests.csproj").write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n'
                f"    <TargetFramework>net{major}.0-windows</TargetFramework>\n"
                "    <UseWindowsForms>true</UseWindowsForms>\n"
                "  </PropertyGroup>\n</Project>\n",
                encoding="utf-8",
            )
            (work / "Probe.cs").write_text(
                "namespace WinTests;\n\npublic static class Probe\n{\n    public static int Value => 1;\n}\n",
                encoding="utf-8",
            )
            declared = {"WORKSPACES": "", "EnableWindowsTargeting": "true"}
            code, stdout, stderr, _ = run_step_script(
                script, work, declared, timeout=600, scratch=scratch, base=env
            )
            self.assertEqual(0, code, stdout + stderr)
            if sys.platform.startswith("linux"):
                code, stdout, stderr, _ = run_step_script(
                    script, work, {"WORKSPACES": ""}, timeout=600, scratch=scratch, base=env
                )
                self.assertNotEqual(0, code, stdout + stderr)
                self.assertIn("NETSDK1100", stdout + stderr)

    @unittest.skipUnless(
        shutil.which("git") and shutil.which("bash") and shutil.which("jq") and os.name == "posix",
        "the step reads the tracked tree with git and runs under bash against a stand-in dotnet",
    )
    def test_validator_dotnet_leg_runs_only_the_projects_declaring_its_line(self) -> None:
        """WORKFLOW.md D1.9: a project not declaring the leg's line is skipped by name, and no declarer fails the leg.

        The step's whole script is run, with the stand-in answering dotnet msbuild from each
        project file's TargetFramework|TargetFrameworks content.
        Five filter defects fail here as they would on a runner.
        They are a prefix match, one property ignored, no trim, no case fold, and an empty selection passing.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test-dotnet"]
        script = step_script_text(job, "Run unit tests step")
        self.assertIn("-getProperty:TargetFramework -getProperty:TargetFrameworks", script)
        flags = "--coverage --coverage-output-format cobertura --results-directory ./coverage"
        # A declares one framework singularly, B a list, and C a suffixed one beside a spaced, upper-case entry.
        projects = {
            "A/ATests.csproj": "net10.0|",
            "B/BTests.csproj": "|net10.0;net11.0",
            "C/CTests.csproj": "|net10.0-windows; NET11.0",
        }
        cases = {
            "11.0": (
                0,
                [
                    f"test --framework net11.0 --project B/BTests.csproj {flags}",
                    f"test --framework net11.0 --project C/CTests.csproj {flags}",
                ],
            ),
            "10.0": (
                0,
                [
                    f"test --framework net10.0 --project A/ATests.csproj {flags}",
                    f"test --framework net10.0 --project B/BTests.csproj {flags}",
                ],
            ),
            "9.0": (1, []),
            "1.0": (1, []),
        }
        for line, (status, want) in cases.items():
            with self.subTest(line=line):
                code, output, ran = run_dotnet_leg(script, projects, line, [])
                self.assertEqual(status, code, output)
                self.assertEqual(want, ran)
                if status:
                    self.assertIn(f"::error::No test project declares net{line}", output)
                if line == "11.0":
                    self.assertIn("Skipping A/ATests.csproj", output)
                if line == "10.0":
                    self.assertIn("Skipping C/CTests.csproj", output)

    @unittest.skipUnless(
        shutil.which("git") and shutil.which("bash") and shutil.which("jq") and os.name == "posix",
        "the step reads the tracked tree with git and runs under bash with jq",
    )
    def test_validator_refuses_a_dotnet_test_exclude_path_naming_no_test_project(self) -> None:
        """WORKFLOW.md D1.2: an excluded path naming no tracked test project fails at entry, naming it.

        The entry job writes the trimmed list the legs read, so a leg matches what was checked.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        declared = yaml_value(workflow, "on", "workflow_call", "inputs", "dotnet-test-exclude")
        self.assertIsNotNone(declared)
        self.assertEqual(
            "false",
            yaml_value(
                workflow, "on", "workflow_call", "inputs", "dotnet-test-exclude", "required"
            ),
        )
        job = job_texts(workflow)["test-matrix"]
        name = "Validate dotnet-test-exclude input step"
        steps: list[str] = re.findall(r"(?m)^      - name: (.*)$", job)
        self.assertLess(steps.index("Checkout code step"), steps.index(name))
        step = yaml_step(job, name)
        self.assertNotIn("        if:", step.split("run: |", 1)[0])
        self.assertEqual(
            "${{ inputs.dotnet-test-exclude }}", yaml_value(step, "env", "DOTNET_TEST_EXCLUDE")
        )
        step_id = yaml_value(step, "id")
        self.assertIn(f"dotnet-test-exclude: ${{{{ steps.{step_id}.outputs.paths }}}}\n", job)
        script = step_script_text(job, name)

        workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tracked = (
            "App/App.csproj",
            "AppTests/AppTests.csproj",
            "WinTests/WinTests.csproj",
            "\u00dcTests/\u00dcTests.csproj",
            "Tab\tTests/TabTests.csproj",
            'Quote"Tests/QuoteTests.csproj',
            "Back\\slashTests/BackTests.csproj",
        )
        for path in tracked:
            (workspace / path).parent.mkdir(parents=True, exist_ok=True)
            (workspace / path).write_text("", encoding="utf-8")
        for command in (["git", "init", "-q"], ["git", "add", "."]):
            run(command, cwd=workspace, env=without_git_location(), check=True, timeout=60)
        (workspace / "LooseTests.csproj").write_text("", encoding="utf-8")

        def check(value: str) -> tuple[int, str, str]:
            # The step runner starts from the process environment, so a hook's GIT_DIR is cleared first.
            with git_location_cleared():
                code, stdout, stderr, written = run_step_script(
                    script, workspace, {"DOTNET_TEST_EXCLUDE": value}
                )
            return code, stdout + stderr, written

        accepted = {
            "": [],
            "WinTests/WinTests.csproj\n": ["WinTests/WinTests.csproj"],
            "\u00dcTests/\u00dcTests.csproj": ["\u00dcTests/\u00dcTests.csproj"],
            "Tab\tTests/TabTests.csproj": ["Tab\tTests/TabTests.csproj"],
            'Quote"Tests/QuoteTests.csproj\nBack\\slashTests/BackTests.csproj': [
                'Quote"Tests/QuoteTests.csproj',
                "Back\\slashTests/BackTests.csproj",
            ],
            "\n  WinTests/WinTests.csproj \r\n\nAppTests/AppTests.csproj\n": [
                "WinTests/WinTests.csproj",
                "AppTests/AppTests.csproj",
            ],
        }
        for value, want in accepted.items():
            with self.subTest(value=value):
                status, log, written = check(value)
                self.assertEqual(0, status, log)
                self.assertEqual(
                    f"paths={json.dumps(want, separators=(',', ':'), ensure_ascii=False)}\n",
                    written,
                )

        refused = {
            "an absent path": ("WinTests/Absent.csproj", "WinTests/Absent.csproj"),
            "a tracked project that is not a test project": ("App/App.csproj", "App/App.csproj"),
            "an untracked test project": ("LooseTests.csproj", "LooseTests.csproj"),
            "a directory": ("WinTests", "lists WinTests,"),
            "a path beside a valid one": (
                "WinTests/WinTests.csproj\nMissingTests.csproj",
                "MissingTests.csproj",
            ),
            "a percent sign": ("100%Tests.csproj", "100%25Tests.csproj"),
        }
        for label, (value, named) in refused.items():
            with self.subTest(label):
                status, log, written = check(value)
                self.assertEqual(1, status, log)
                self.assertRegex(log, r"(?m)^::error::The dotnet-test-exclude input lists ")
                self.assertIn(named, log)
                self.assertEqual("", written)

        with self.subTest("git cannot list"), git_location_cleared():
            code, stdout, stderr, written = run_step_script(
                script, workspace, {"DOTNET_TEST_EXCLUDE": "", "GIT_DIR": str(workspace / "absent")}
            )
            self.assertNotEqual(0, code, stdout + stderr)
            self.assertEqual("", written)

    @unittest.skipUnless(
        shutil.which("git") and shutil.which("bash") and shutil.which("jq") and os.name == "posix",
        "the step reads the tracked tree with git and runs under bash against a stand-in dotnet",
    )
    def test_validator_dotnet_leg_skips_each_excluded_project_by_name(self) -> None:
        """WORKFLOW.md D1.9: a leg skips and names each excluded project.

        A leg passes with a notice where the list holds every test project, or every one declaring
        its line. A line no project declares still fails while a project stays unlisted. A listed
        project whose evaluation fails counts as a declarer, while an unlisted one fails the leg.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["unit-test-dotnet"]
        self.assertEqual(
            "${{ needs.test-matrix.outputs.dotnet-test-exclude }}",
            yaml_value(yaml_step(job, "Run unit tests step"), "env", "DOTNET_TEST_EXCLUDE"),
        )
        script = step_script_text(job, "Run unit tests step")
        flags = "--coverage --coverage-output-format cobertura --results-directory ./coverage"
        projects = {
            "A/ATests.csproj": "net10.0|",
            "B/BTests.csproj": "|net10.0;net11.0",
            "\u00dc/\u00dcTests.csproj": "net8.0|",
        }
        windows_only = {"W/WTests.csproj": "net10.0-windows|"}

        def skipped(project: str) -> str:
            return f"Skipping {project}, which the dotnet-test-exclude input excludes."

        notice = "::notice::The dotnet-test-exclude input leaves the .NET {line} leg"
        cases = {
            "one of two declarers excluded": (
                projects,
                "10.0",
                ["A/ATests.csproj"],
                0,
                [f"test --framework net10.0 --project B/BTests.csproj {flags}"],
                [skipped("A/ATests.csproj")],
            ),
            "an excluded project not declaring the line": (
                projects,
                "11.0",
                ["A/ATests.csproj"],
                0,
                [f"test --framework net11.0 --project B/BTests.csproj {flags}"],
                [skipped("A/ATests.csproj")],
            ),
            "every declarer excluded": (
                projects,
                "10.0",
                ["A/ATests.csproj", "B/BTests.csproj"],
                0,
                [],
                [
                    skipped("A/ATests.csproj"),
                    skipped("B/BTests.csproj"),
                    notice.format(line="10.0"),
                ],
            ),
            "the only declarer of the line excluded": (
                projects,
                "11.0",
                ["B/BTests.csproj"],
                0,
                [],
                [
                    "Skipping A/ATests.csproj, which does not declare net11.0.",
                    skipped("B/BTests.csproj"),
                    notice.format(line="11.0"),
                ],
            ),
            "a non-ASCII path excluded": (
                projects,
                "8.0",
                ["\u00dc/\u00dcTests.csproj"],
                0,
                [],
                [skipped("\u00dc/\u00dcTests.csproj"), notice.format(line="8.0")],
            ),
            "a tab, a double quote, and a backslash in excluded and run paths": (
                {
                    "T\tab/T\tabTests.csproj": "net10.0|",
                    'Q"/Q"Tests.csproj': "net10.0|",
                    "B\\/B\\Tests.csproj": "net10.0|",
                },
                "10.0",
                ["T\tab/T\tabTests.csproj"],
                0,
                [
                    f"test --framework net10.0 --project B\\/B\\Tests.csproj {flags}",
                    f'test --framework net10.0 --project Q"/Q"Tests.csproj {flags}',
                ],
                [skipped("T\tab/T\tabTests.csproj")],
            ),
            "a Windows-only tree wholly excluded": (
                windows_only,
                "10.0",
                ["W/WTests.csproj"],
                0,
                [],
                [skipped("W/WTests.csproj"), notice.format(line="10.0")],
            ),
            "a listed Windows-only project declaring the line beside an unlisted project": (
                {"W/WTests.csproj": "net10.0-windows|", "\u00dc/\u00dcTests.csproj": "net8.0|"},
                "10.0",
                ["W/WTests.csproj"],
                0,
                [],
                [
                    skipped("W/WTests.csproj"),
                    "Skipping \u00dc/\u00dcTests.csproj, which does not declare net10.0.",
                    notice.format(line="10.0"),
                ],
            ),
            "a line no project declares": (
                projects,
                "9.0",
                ["A/ATests.csproj"],
                1,
                [],
                [skipped("A/ATests.csproj"), "::error::No test project declares net9.0"],
            ),
            "a listed project whose evaluation fails as the only possible declarer": (
                {**projects, "W/WTests.csproj": "evaluation-fails"},
                "9.0",
                ["W/WTests.csproj"],
                0,
                [],
                [
                    skipped("W/WTests.csproj"),
                    "Could not evaluate W/WTests.csproj on this runner",
                    notice.format(line="9.0"),
                ],
            ),
            "a listed project whose evaluation fails": (
                {**projects, "W/WTests.csproj": "evaluation-fails"},
                "10.0",
                ["W/WTests.csproj"],
                0,
                [
                    f"test --framework net10.0 --project A/ATests.csproj {flags}",
                    f"test --framework net10.0 --project B/BTests.csproj {flags}",
                ],
                [skipped("W/WTests.csproj")],
            ),
            "an unlisted project whose evaluation fails": (
                {**projects, "W/WTests.csproj": "evaluation-fails"},
                "10.0",
                ["A/ATests.csproj"],
                1,
                [],
                ["error MSB4019: W/WTests.csproj imports a missing project."],
            ),
        }
        for label, (tree, line, excluded, status, want, logged) in cases.items():
            with self.subTest(label):
                code, output, ran = run_dotnet_leg(script, tree, line, excluded)
                self.assertEqual(status, code, output)
                self.assertEqual(want, ran)
                for text in logged:
                    self.assertIn(text, output)

        with self.subTest("git cannot list"), tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            env = dotnet_tree(scratch, projects)
            env |= {
                "DOTNET_VERSION": "10.0",
                "DOTNET_TEST_EXCLUDE": "[]",
                "GIT_DIR": str(scratch / "absent"),
            }
            code, output, ran = run_dotnet_step(script, scratch, env)
            self.assertNotEqual(0, code, output)
            self.assertNotIn("::error::No test project declares", output)
            self.assertEqual([], ran)

    @unittest.skipUnless(shutil.which("jq"), "jq is what the step under test runs")
    def test_validator_refuses_a_first_python_entry_off_the_selected_line(self) -> None:
        """WORKFLOW.md D2.1: the entry job refuses a first entry other than the selected line.

        It does so for a caller with a Python directory, before lint or any unit-test leg starts.
        """
        jobs = job_texts((REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8"))
        job = jobs["test-matrix"]
        name = "Validate first python-versions entry step"
        steps: list[str] = re.findall(r"(?m)^      - (.*)$", job)
        check = steps.index(f"name: {name}")
        self.assertLess(steps.index("name: Validate python-versions input step"), check)
        self.assertLess(check, steps.index("name: Build unit-test matrix step"))
        for dependent in ("lint", "unit-test"):
            with self.subTest(job=dependent):
                self.assertIn("    needs: test-matrix\n", jobs[dependent])
                self.assertNotIn("differs from the line", jobs[dependent])
        step = yaml_step(job, name)
        self.assertEqual("steps.python-directories.outputs.any == 'true'", yaml_value(step, "if"))
        self.assertEqual(
            "${{ steps.python-version.outputs.selected }}", yaml_value(step, "env", "SELECTED")
        )
        script = step_script_text(job, name)
        cases = {
            ('["3.14"]', ""): 0,
            ('["3.13"]', "3.13"): 0,
            ('["3.13", "3.14"]', "3.13"): 0,
            ('["3.14", "3.13"]', "3.13"): 1,
            ('["3.14"]', "3.13"): 1,
            ('[" 3.13"]', "3.13"): 1,
            ('["3.13\\n"]', "3.13"): 1,
        }
        for (versions, line), status in cases.items():
            with (
                self.subTest(versions=versions, selected=line),
                tempfile.TemporaryDirectory() as scratch,
            ):
                env = {"PYTHON_VERSIONS": versions, "SELECTED": line}
                code, stdout, stderr, written = run_step_script(script, Path(scratch), env)
                self.assertEqual(status, code, stdout + stderr)
                self.assertEqual("", written)
                if status:
                    self.assertIn("::error::The first python-versions entry differs", stdout)
                else:
                    self.assertEqual("", stdout)

    @unittest.skipUnless(shutil.which("jq"), "jq is what the step under test runs")
    def test_validator_refuses_a_python_versions_value_fromjson_would_admit(self) -> None:
        """fromJSON admits a JSON array of numbers, which is not a list of interpreter versions.

        An empty entry is the value that would otherwise carry a run green on an interpreter nobody
        chose. That is because setup-uv reads an empty input as an absent one. An unquoted entry is
        admitted by fromJSON as a number, and uv resolves some of those rather than refusing them.
        That shape carries a run green too. The step's whole script is run here, not just its filter.
        This is because inverting the condition or exiting zero would leave a filter-only assertion
        green while the step admitted everything. It is run from a file rather than through `-c`, for the reason
        `host_capability.bash_path` gives.
        """
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = job_texts(workflow)["test-matrix"]
        unit_test = job_texts(workflow)["unit-test"]

        # The guard has to precede the build it guards, and the unit-test job runs only after this job.
        # Matched on the dash rather than on a name: key, or a step leading with uses: would slip in ahead unseen.
        steps: list[str] = re.findall(r"(?m)^      - (.*)$", job)
        guard = steps.index("name: Validate python-versions input step")
        self.assertLess(guard, steps.index("name: Build unit-test matrix step"))
        self.assertNotIn("Validate python-versions input step", unit_test)
        self.assertIn("    needs: test-matrix\n", unit_test)

        marker = "      - name: Validate python-versions input step\n"
        self.assertIn(marker, job)
        script = step_script_text(job, "Validate python-versions input step")
        self.assertIn("jq -e", script)
        self.assertIn("::error::The python-versions input must be", script)
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def check(value: str) -> tuple[int, str]:
            code, stdout, stderr, _ = run_step_script(script, scratch, {"PYTHON_VERSIONS": value})
            return code, stdout + stderr

        cases = {
            # Reachable: a non-empty JSON array expands into legs whatever its entries hold.
            '["3.13"]': 0,
            '["3.13", "3.14"]': 0,
            # Reached by interpolating an unset value, and green on an unpinned interpreter if admitted.
            '[""]': 1,
            # The same path, since setup-uv trims before it decides an input is absent.
            '[" "]': 1,
            # The plausible slip, the input being a quoted string already, and well-formed JSON.
            "[3.13, 3.14]": 1,
            # The integer form of it, which uv resolves rather than refuses.
            "[3]": 1,
            '["3.13"] ["3.14"]': 1,
            "[]": 1,
            '"3.13"': 1,
            "{}": 1,
            "3.13": 1,
            "": 1,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(expected, check(value)[0])

        # The annotation carries the rejected value back.
        # The runner reads a workflow command off any line starting with one, so an unescaped newline starts a second.
        code, output = check('["3.13"]\n::error::injected')
        self.assertEqual(1, code)
        emitted = output.splitlines()
        self.assertEqual(1, len(emitted))
        self.assertIn("%0A", emitted[0])

        # A carriage return is the third escape, and without this nothing here would notice its removal.
        code, output = check("x\ry")
        self.assertEqual(1, code)
        self.assertIn("got: x%0Dy", output)

        # A bare percent must reach the annotation encoded.
        # Their order is what the %0A assertion above covers instead, not this one.
        # Substituting the percent last renders a newline %250A, which fails there and passes here.
        code, output = check("%")
        self.assertEqual(1, code)
        self.assertIn("got: %25", output)

    def test_audit_bash_blocks_are_not_labeled_as_posix_shell(self) -> None:
        audit = (REPO / "AUDIT.md").read_text(encoding="utf-8")

        self.assertEqual([], mislabeled_posix_blocks(audit))
        # The same predicate is exercised on documents that must trip it.
        # One that only ever sees a clean file can stop working with nothing to show for it.
        # Every token and every spelling of the label is covered.
        # Losing one of either is a check that quietly stops catching a whole shape.
        bodies = {
            "<(": "diff <(a) b",
            "<<<": 'grep -q x <<<"$y"',
            "$'": "x=$'a\\n'",
            "[[": "[[ -n $x ]]",
        }
        for label in ("sh", "shell", "Shell"):
            for token, body in bodies.items():
                with self.subTest(label=label, token=token):
                    self.assertEqual(
                        [(1, label)],
                        mislabeled_posix_blocks(f"```{label}\n{body}\n```\n"),
                    )


# Answers the property read the way dotnet msbuild does, from a project file holding TargetFramework|TargetFrameworks.
# A project file holding evaluation-fails fails the read, as a project importing targets the runner lacks does.
DOTNET_MSBUILD_STAND_IN = (
    'if [ "$1" = msbuild ]; then fw="$(cat "$2")"; fw="${fw:-|net10.0}"; '
    'if [ "$fw" = evaluation-fails ]; then echo "error MSB4019: $2 imports a missing project." >&2; exit 1; fi; '
    'printf \'{"Properties":{"TargetFramework":"%s","TargetFrameworks":"%s"}}\\n\' '
    '"${fw%%|*}" "${fw#*|}"; exit 0; fi\n'
)

# What the stand-in dotnet does after logging a call other than msbuild: write one report, as dotnet test does.
DOTNET_REPORT_WRITER = (
    'mkdir -p ./coverage && echo "<coverage/>" > "./coverage/$RANDOM.cobertura.xml"'
)


def dotnet_tree(
    scratch: Path,
    projects: dict[str, str],
    writer: str = DOTNET_REPORT_WRITER,
    untracked: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a tracked tree under `scratch`/work holding `projects`, and a stand-in dotnet beside it.

    Each project file holds its TargetFramework|TargetFrameworks content, which the stand-in
    answers msbuild with. It logs any other call, then runs `writer`. Each `untracked` file is
    written after the tree is tracked. Returns the environment that puts the stand-in on PATH.
    """
    bin_dir, work, log = scratch / "bin", scratch / "work", scratch / "log"
    bin_dir.mkdir()
    stand_in = bin_dir / "dotnet"
    stand_in.write_text(
        f'#!/usr/bin/env bash\n{DOTNET_MSBUILD_STAND_IN}echo "$*" >> "$STUB_LOG"\n{writer}\n',
        encoding="utf-8",
    )
    stand_in.chmod(0o755)
    work.mkdir()
    for path, frameworks in projects.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(frameworks, encoding="utf-8")
    for command in (["git", "init", "-q"], ["git", "add", "."]):
        run(command, cwd=work, env=without_git_location(), check=True, timeout=60)
    for path, text in (untracked or {}).items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text, encoding="utf-8")
    log.write_text("", encoding="utf-8")
    return {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
        "STUB_LOG": str(log),
    }


def run_dotnet_step(script: str, scratch: Path, env: dict[str, str]) -> tuple[int, str, list[str]]:
    """Run a .NET step's `script` in the tree `dotnet_tree` built under `scratch`, with `env` added.

    Returns the exit status, the step's output, and each call the stand-in dotnet logged.
    """
    code, stdout, stderr, _ = run_step_script(
        script, scratch / "work", env, scratch=scratch, base=without_git_location()
    )
    return code, stdout + stderr, (scratch / "log").read_text(encoding="utf-8").splitlines()


def run_dotnet_leg(
    script: str, projects: dict[str, str], line: str, excluded: list[str]
) -> tuple[int, str, list[str]]:
    """Run the .NET leg's `script` on `line` over a tracked tree holding `projects`.

    `excluded` is the list the entry job hands the leg. Returns what `run_dotnet_step` returns.
    """
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        env = dotnet_tree(scratch, projects)
        env |= {"DOTNET_VERSION": line, "DOTNET_TEST_EXCLUDE": json.dumps(excluded)}
        return run_dotnet_step(script, scratch, env)


def run_selection_step(
    action: Path, name: str, selector: str, content: bytes | None, env: dict[str, str]
) -> tuple[int, str, str, list[str]]:
    """Run an action's selection step where `selector` holds `content`, or is absent where it is None.

    Returns the exit status, the step's stdout and stderr, and its output lines.
    """
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        if content is not None:
            (workspace / selector).write_bytes(content)
        code, stdout, stderr, written = run_step_script(step_script(action, name), workspace, env)
        return code, stdout, stderr, written.splitlines()


RELEASE_VERSION_ENV = {
    "BRANCH": "main",
    "SEMVER2": "1.2.3",
    "ASSEMBLY_VERSION": "1.0.0.0",
    "ASSEMBLY_FILE_VERSION": "1.2.3.0",
    "ASSEMBLY_INFORMATIONAL_VERSION": "1.2.3+0000000",
}


def dotnet_fixture_env(scratch: Path) -> tuple[dict[str, str], int]:
    """An environment that keeps the SDK's state under `scratch`, and the SDK's major line.

    Skips the calling test where no dotnet on PATH carries an SDK to build a fixture with.
    """
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        raise unittest.SkipTest("no dotnet SDK on PATH to build the multi-targeted fixture with")
    env = {
        **os.environ,
        "TMPDIR": str(scratch),
        "DOTNET_CLI_HOME": str(scratch / "home"),
        "DOTNET_ADD_GLOBAL_TOOLS_TO_PATH": "false",
        "NUGET_PACKAGES": str(scratch / "packages"),
        "DOTNET_NOLOGO": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "MSBUILDDISABLENODEREUSE": "1",
        "UseSharedCompilation": "false",
    }
    sdk = run(
        [dotnet, "--version"],
        cwd=scratch,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    if sdk.returncode != 0:
        raise unittest.SkipTest("the dotnet on PATH carries no SDK to build the fixture with")
    return env, int(sdk.stdout.strip().split(".", 1)[0])


def windows_user_path() -> str | None:
    """The user's PATH as the registry stores it, unexpanded, or None where the user holds none."""
    if sys.platform != "win32":
        raise unittest.SkipTest("only Windows keeps the user PATH in the registry")
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        try:
            value, _ = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return None
    return str(value)


class DotnetFixtureUserPathCase(unittest.TestCase):
    """The .NET SDK's first run under a fixture's scratch home leaves the user's PATH alone."""

    @unittest.skipUnless(
        sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true",
        "only Windows keeps a user PATH the SDK edits, and only a CI runner's may be put at risk",
    )
    def test_the_first_sdk_command_adds_nothing_to_the_users_path(self) -> None:
        """Runs `msbuild -version`, since the SDK answers `--version` with no first-run setup."""
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            env, _ = dotnet_fixture_env(scratch)
            before = windows_user_path()
            built = run(
                ["dotnet", "msbuild", "-version"],
                cwd=scratch,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=600,
            )
            after = windows_user_path()
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            sentinels = list((scratch / "home" / ".dotnet").glob("*.dotnetFirstUseSentinel"))
            self.assertTrue(sentinels, "the SDK ran no first-run setup under the scratch home")
            self.assertEqual(before, after)


class NugetMultiTargetCase(unittest.TestCase):
    """The NuGet default packs each target framework's own build, and archives the packages alone."""

    ACTION = REPO / ".github/actions/nuget-build-default/action.yml"

    def test_each_target_framework_packs_its_own_assembly(self) -> None:
        """A command-line OutputPath is global, so every inner build would write one folder.

        The package would then carry the last-built assembly under every lib/<tfm>/.
        """
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            env, major = dotnet_fixture_env(scratch)
            frameworks = {f"net{line}.0": line for line in (major - 1, major)}
            project = scratch / "Fixture" / "Fixture.csproj"
            project.parent.mkdir()
            project.write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n'
                f"    <TargetFrameworks>{';'.join(frameworks)}</TargetFrameworks>\n"
                "    <GeneratePackageOnBuild>true</GeneratePackageOnBuild>\n"
                "  </PropertyGroup>\n</Project>\n",
                encoding="utf-8",
            )
            (project.parent / "Fixture.cs").write_text(
                "namespace Fixture;\n\npublic static class Probe\n{\n    public static int Value => 1;\n}\n",
                encoding="utf-8",
            )
            runner_temp = scratch / "runner"
            runner_temp.mkdir()
            code, stdout, stderr, _ = run_step_script(
                step_script(self.ACTION, "Build library step"),
                scratch,
                {
                    **env,
                    **RELEASE_VERSION_ENV,
                    "RUNNER_TEMP": str(runner_temp),
                    "PROJECT_FILE": str(project),
                },
                timeout=600,
            )
            self.assertEqual(code, 0, stdout + stderr)
            packages = sorted((runner_temp / "publish").glob("*.nupkg"))
            self.assertEqual([path.name for path in packages], ["Fixture.1.2.3.nupkg"])
            with zipfile.ZipFile(packages[0]) as package:
                assemblies = {
                    framework: package.read(f"lib/{framework}/Fixture.dll")
                    for framework in frameworks
                }
        digests = {hashlib.sha256(assembly).hexdigest() for assembly in assemblies.values()}
        self.assertEqual(len(digests), len(frameworks))
        for framework, line in frameworks.items():
            with self.subTest(framework=framework):
                self.assertIn(f".NETCoreApp,Version=v{line}.0".encode(), assemblies[framework])

    def test_the_release_archive_carries_the_packages_alone(self) -> None:
        """Loose build output beside the packages is the layout a multi-targeted build cannot share."""
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            stub = scratch / "bin" / "7z"
            stub.parent.mkdir()
            stub.write_text(
                '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$RUNNER_TEMP/archived"\n',
                encoding="utf-8",
                newline="\n",
            )
            stub.chmod(0o755)
            script = step_script(self.ACTION, "Zip output step")

            def zip_step(*names: str) -> tuple[int, str, list[str]]:
                runner_temp = scratch / f"runner-{len(names)}"
                (runner_temp / "publish").mkdir(parents=True)
                for name in names:
                    (runner_temp / "publish" / name).write_bytes(b"")
                code, stdout, _, _ = run_step_script(
                    script,
                    scratch,
                    {
                        "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}",
                        "RUNNER_TEMP": str(runner_temp),
                    },
                )
                archived = runner_temp / "archived"
                lines = (
                    archived.read_text(encoding="utf-8").splitlines() if archived.exists() else []
                )
                return code, stdout, [Path(line).name for line in lines]

            code, _, archived = zip_step(
                "Fixture.dll", "Fixture.1.2.3.nupkg", "Fixture.1.2.3.snupkg"
            )
            self.assertEqual(code, 0)
            self.assertEqual(
                archived, ["a", "-t7z", "nuget.7z", "Fixture.1.2.3.nupkg", "Fixture.1.2.3.snupkg"]
            )
            code, _, archived = zip_step("Fixture.dll", "Fixture.1.2.3.nupkg")
            self.assertEqual(code, 0)
            self.assertEqual(archived, ["a", "-t7z", "nuget.7z", "Fixture.1.2.3.nupkg"])

    def test_the_build_passes_no_global_output_path(self) -> None:
        script = step_script(self.ACTION, "Build library step")
        self.assertNotRegex(script, r"(?i)-p(roperty)?:OutputPath=")
        self.assertIn('-property:PackageOutputPath="$RUNNER_TEMP/publish/"', script)


class DotnetPublishFrameworkCase(unittest.TestCase):
    """The .NET publish default publishes the one framework a multi-targeted app names."""

    ACTION = REPO / ".github/actions/dotnet-publish-default/action.yml"
    STEP = "Publish .NET project step"

    def run_publish(
        self, scratch: Path, env: dict[str, str], project: Path, framework: str
    ) -> tuple[int, str, Path]:
        """Run the publish step on a smoke run of `project`, returning its status, its output, and its RUNNER_TEMP."""
        runner_temp = Path(tempfile.mkdtemp(prefix="runner-", dir=scratch))
        code, stdout, stderr, _ = run_step_script(
            step_script(self.ACTION, self.STEP),
            scratch,
            {
                **env,
                **RELEASE_VERSION_ENV,
                "RUNNER_TEMP": str(runner_temp),
                "SMOKE": "true",
                "PROJECT_FILE": str(project),
                "FRAMEWORK": framework,
            },
            timeout=600,
        )
        return code, stdout + stderr, runner_temp

    def test_a_multi_targeted_app_publishes_the_named_framework(self) -> None:
        """The SDK refuses to publish a multi-targeted project with no framework named (NETSDK1129).

        The framework named is the earlier line, so a publish falling back to the last one fails.
        """
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            env, major = dotnet_fixture_env(scratch)
            named, other = f"net{major - 1}.0", f"net{major}.0"
            project = scratch / "Fixture" / "Fixture.csproj"
            project.parent.mkdir()
            project.write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n'
                "    <OutputType>Exe</OutputType>\n"
                f"    <TargetFrameworks>{named};{other}</TargetFrameworks>\n"
                "  </PropertyGroup>\n</Project>\n",
                encoding="utf-8",
            )
            (project.parent / "Program.cs").write_text(
                "System.Console.WriteLine(1);\n", encoding="utf-8"
            )
            code, output, _ = self.run_publish(scratch, env, project, "")
            self.assertNotEqual(code, 0, output)
            self.assertIn("NETSDK1129", output)
            code, output, runner_temp = self.run_publish(scratch, env, project, named)
            self.assertEqual(code, 0, output)
            publish = runner_temp / "publish"
            runtimes = sorted(path.name for path in publish.iterdir())
            self.assertEqual(runtimes, ["linux-x64", "win-x64"])
            for runtime in runtimes:
                with self.subTest(runtime=runtime):
                    config: dict[str, Any] = json.loads(
                        (publish / runtime / "Fixture.runtimeconfig.json").read_text(
                            encoding="utf-8"
                        )
                    )
                    self.assertEqual(config["runtimeOptions"]["tfm"], named)
                    self.assertIn(
                        f".NETCoreApp,Version=v{major - 1}.0".encode(),
                        (publish / runtime / "Fixture.dll").read_bytes(),
                    )

    def test_the_framework_reaches_dotnet_only_where_named(self) -> None:
        """An empty input passes no --framework, and a named one reaches every runtime's publish."""
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            stub = scratch / "bin" / "dotnet"
            stub.parent.mkdir()
            stub.write_text(
                '#!/usr/bin/env bash\nprintf "%s\\n" "$@" >> "$RUNNER_TEMP/dotnet-args"\n',
                encoding="utf-8",
                newline="\n",
            )
            stub.chmod(0o755)
            env = {**os.environ, "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}"}
            project = scratch / "Fixture.csproj"

            def calls(runner_temp: Path) -> list[str]:
                args = runner_temp / "dotnet-args"
                return args.read_text(encoding="utf-8").splitlines() if args.exists() else []

            code, output, runner_temp = self.run_publish(scratch, env, project, "")
            self.assertEqual(code, 0, output)
            self.assertNotIn("--framework", calls(runner_temp))
            self.assertEqual(calls(runner_temp).count("publish"), 2)
            code, output, runner_temp = self.run_publish(scratch, env, project, "net10.0")
            self.assertEqual(code, 0, output)
            args = calls(runner_temp)
            self.assertEqual(args.count("--framework"), 2)
            self.assertEqual(args[args.index("--framework") + 1], "net10.0")

    def test_the_release_task_threads_the_framework_to_the_hub_default_alone(self) -> None:
        """A caller's own hook declares its own inputs, so an undeclared one would only warn there."""
        release = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        steps = job_texts(release)["dotnet-publish"]
        self.assertEqual(
            yaml_value(
                yaml_step(steps, "Run hub dotnet-publish default step"), "with", "framework"
            ),
            "${{ inputs.dotnet_publish_framework }}",
        )
        self.assertIsNone(
            yaml_value(yaml_step(steps, "Run caller dotnet-publish hook step"), "with", "framework")
        )
        declared = yaml_value(release, "on", "workflow_call", "inputs", "dotnet_publish_framework")
        self.assertEqual(declared, "")
        action = self.ACTION.read_text(encoding="utf-8")
        self.assertEqual(yaml_value(action, "inputs", "framework", "default"), "''")


class DotnetSdkLineCase(unittest.TestCase):
    """The hub's .NET SDK steps install the line the caller's global.json selects, else 10.x."""

    ACTION = REPO / ".github/actions/dotnet-sdk/action.yml"
    SELECT = "Select .NET SDK line step"
    last_stdout = ""
    last_lines: tuple[str, ...] = ()

    def select(
        self, global_json: str | bytes | None, versions: str = "", require: str = "false"
    ) -> list[str]:
        """The outputs the selection step writes in a workspace holding `global_json`, or none.

        The step's own stdout, where its workflow commands go, is kept in `last_stdout`.
        """
        code, outputs = self.run_select(global_json, versions, require)
        self.assertEqual(code, 0, self.last_stdout)
        return outputs

    def run_select(
        self, global_json: str | bytes | None, versions: str, require: str = "false"
    ) -> tuple[int, list[str]]:
        """The selection step's exit status and outputs, given its versions and require inputs."""
        bash = bash_or_skip()
        # Asked of bash, since the step finds python3 the way bash does, and a found alias may not run.
        probe = run([bash, "-c", "python3 -c pass"], capture_output=True, check=False, timeout=30)
        if probe.returncode != 0:
            self.skipTest(
                "the selection step reads global.json with python3, which bash here cannot run"
            )
        if isinstance(global_json, str):
            global_json = global_json.encode("utf-8")
        code, self.last_stdout, _, outputs = run_selection_step(
            self.ACTION,
            self.SELECT,
            "global.json",
            global_json,
            {"VERSIONS": versions, "REQUIRE": require},
        )
        # The reported lines are asserted by their own test, so the install outputs read as they did.
        self.last_lines = tuple(line for line in outputs if line.startswith("lines="))
        return code, [line for line in outputs if not line.startswith("lines=")]

    def test_versions_install_every_line_beside_the_selected_one(self) -> None:
        """A multi-targeted test project runs each framework under its own runtime, so each line installs."""
        selects = json.dumps({"sdk": {"version": "11.0.100", "rollForward": "latestFeature"}})
        self.assertEqual(
            self.select(selects, '["11.0", "10.0"]'),
            [
                "global-json-file=global.json",
                "dotnet-version<<DOTNET_VERSIONS",
                "10.0.x",
                "DOTNET_VERSIONS",
            ],
        )
        self.assertEqual(self.select(selects, '["11.0"]'), ["global-json-file=global.json"])
        self.assertEqual(self.select(selects, " "), ["global-json-file=global.json"])

    def test_versions_without_a_selecting_global_json_install_every_entry(self) -> None:
        expected = ["dotnet-version<<DOTNET_VERSIONS", "11.0.x", "10.0.x", "DOTNET_VERSIONS"]
        self.assertEqual(self.select(None, '["11.0", "10.0"]'), expected)
        runner_only = json.dumps({"test": {"runner": "Microsoft.Testing.Platform"}})
        self.assertEqual(self.select(runner_only, '["11.0", "10.0"]'), expected)
        self.assertEqual(self.select("{not json", '["11.0", "10.0"]'), expected)
        self.assertIn("so this installs every versions entry.", self.last_stdout)

    def test_a_required_selector_that_is_missing_fails(self) -> None:
        """The lint job passes require, so a caller with a project and no selected line fails rather than builds on the fallback."""
        runner_only = json.dumps({"test": {"runner": "Microsoft.Testing.Platform"}})
        for name, content in (
            ("absent", None),
            ("unreadable", "{not json"),
            ("no sdk.version", runner_only),
            ("a scalar document", "7"),
            ("an array document", "[1]"),
        ):
            for versions in ("", '["11.0", "10.0"]'):
                with self.subTest(case=name, versions=versions):
                    code, outputs = self.run_select(content, versions, "true")
                    self.assertNotEqual(code, 0)
                    self.assertEqual(outputs, [])
                    self.assertIn("::error::", self.last_stdout)
                    self.assertIn("Toolchain Versions", self.last_stdout)

    def test_a_required_selector_that_is_present_passes(self) -> None:
        selects = json.dumps({"sdk": {"version": "10.0.100"}})
        self.assertEqual(self.select(selects, "", "true"), ["global-json-file=global.json"])
        self.assertEqual(self.last_lines, ('lines=["10.0"]',))

    def test_an_unrequired_missing_selector_takes_the_fallback_without_an_error(self) -> None:
        self.assertEqual(self.select(None), ["dotnet-version=10.x"])
        self.assertNotIn("::error::", self.last_stdout)

    def test_an_unrequired_non_object_global_json_selects_no_line(self) -> None:
        """A JSON scalar or array document is no selection, so the fallback or the versions entries apply."""
        for content in ("7", "[1]"):
            with self.subTest(content=content):
                self.assertEqual(self.select(content), ["dotnet-version=10.x"])
                self.assertNotIn("::error::", self.last_stdout)
                self.assertEqual(
                    self.select(content, '["11.0", "10.0"]'),
                    ["dotnet-version<<DOTNET_VERSIONS", "11.0.x", "10.0.x", "DOTNET_VERSIONS"],
                )
                self.assertNotIn("::error::", self.last_stdout)

    def test_the_lint_job_requires_the_selector(self) -> None:
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        jobs = job_texts(workflow)
        setup = yaml_step(jobs["lint"], "Setup .NET SDK step")
        self.assertEqual(yaml_value(setup, "with", "require"), "'true'")
        self.assertEqual(yaml_value(setup, "if"), "hashFiles('**/*.csproj') != ''")
        for job in ("test-matrix", "unit-test-dotnet"):
            with self.subTest(job=job):
                body = jobs[job]
                self.assertNotIn("require: 'true'", body)

    def test_a_first_versions_entry_off_the_selected_line_is_refused(self) -> None:
        """The release builds every framework with the SDK global.json selects, so the list cannot lead with another."""
        selects = json.dumps({"sdk": {"version": "11.0.100"}})
        code, outputs = self.run_select(selects, '["10.0", "11.0"]')
        self.assertNotEqual(code, 0)
        self.assertEqual(outputs, [])
        self.assertIn("::error::The first versions entry differs", self.last_stdout)

    def test_a_malformed_versions_value_is_refused(self) -> None:
        selects = json.dumps({"sdk": {"version": "11.0.100"}})
        for value in (
            "[11.0]",
            "[]",
            '"11.0"',
            '["11"]',
            '["11.0.x"]',
            '["11.0", 10]',
            "{not json",
        ):
            with self.subTest(value=value):
                code, outputs = self.run_select(selects, value)
                self.assertNotEqual(code, 0)
                self.assertEqual(outputs, [])
                self.assertIn("::error::The versions input must be", self.last_stdout)

    def test_validate_task_hands_dotnet_versions_to_every_sdk_step(self) -> None:
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        self.assertIn("      dotnet-versions:\n", workflow)
        jobs = job_texts(workflow)
        users = sorted(
            job for job, body in jobs.items() if "uses: $/.github/actions/dotnet-sdk" in body
        )
        self.assertEqual(users, ["lint", "test-matrix", "unit-test-dotnet"])
        for job in ("lint", "unit-test-dotnet"):
            with self.subTest(job=job):
                setup = yaml_step(jobs[job], "Setup .NET SDK step")
                self.assertEqual(
                    yaml_value(setup, "with", "versions"), "${{ inputs.dotnet-versions }}"
                )
                self.assertIsNone(yaml_value(setup, "with", "install"))

    def test_the_entry_job_validates_dotnet_versions_before_any_build(self) -> None:
        """WORKFLOW.md D2.1: the cross-input check runs once in the job the lint and unit-test jobs wait on, installing nothing."""
        workflow = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        jobs = job_texts(workflow)
        entry = jobs["test-matrix"]
        check = yaml_step(entry, "Validate dotnet-versions input step")
        self.assertEqual(yaml_value(check, "uses"), "$/.github/actions/dotnet-sdk")
        self.assertEqual(yaml_value(check, "with", "versions"), "${{ inputs.dotnet-versions }}")
        self.assertEqual(yaml_value(check, "with", "install"), "'false'")
        # The step runs whether or not the input is set, since it also reports the line a caller naming none tests under.
        self.assertIsNone(yaml_value(check, "if"))
        checkout = yaml_step(entry, "Checkout code step")
        self.assertIsNone(yaml_value(checkout, "if"))
        for job in ("lint", "unit-test", "unit-test-dotnet"):
            with self.subTest(job=job):
                self.assertIn("    needs: test-matrix\n", jobs[job])
        action = self.ACTION.read_text(encoding="utf-8")
        setup = yaml_step(action, "Setup .NET SDK step")
        self.assertEqual(yaml_value(setup, "if"), "${{ inputs.install != 'false' }}")

    def test_a_global_json_selecting_a_line_is_read(self) -> None:
        selects = json.dumps({"sdk": {"version": "11.0.100", "rollForward": "latestFeature"}})
        self.assertEqual(self.select(selects), ["global-json-file=global.json"])

    def test_a_caller_without_an_sdk_version_gets_10x(self) -> None:
        runner_only = json.dumps({"test": {"runner": "Microsoft.Testing.Platform"}})
        fallback = f"dotnet-version={baseline_line()[0]}.x"
        self.assertEqual(self.select(runner_only), [fallback])
        self.assertEqual(self.select(None), [fallback])
        self.assertEqual(self.select(json.dumps({"sdk": None})), [fallback])

    def test_the_reported_lines_are_the_versions_else_the_selected_line_else_the_fallback(
        self,
    ) -> None:
        """Each reported line becomes one dotnet test leg, so the selection and the legs cannot disagree."""
        selects = json.dumps({"sdk": {"version": "11.0.100", "rollForward": "latestFeature"}})
        runner_only = json.dumps({"test": {"runner": "Microsoft.Testing.Platform"}})
        fallback = baseline_line()[0]
        for name, global_json, versions, want in (
            ("versions", selects, '["11.0", "10.0"]', ["11.0", "10.0"]),
            (
                "versions without a selecting file",
                runner_only,
                '["11.0", "10.0"]',
                ["11.0", "10.0"],
            ),
            ("the selected line", selects, "", ["11.0"]),
            ("the fallback", runner_only, "", [f"{fallback}.0"]),
            ("no file", None, "", [f"{fallback}.0"]),
        ):
            with self.subTest(case=name):
                self.select(global_json, versions)
                self.assertEqual(self.last_lines, ("lines=" + json.dumps(want),))

    def test_a_selected_version_with_no_line_fails(self) -> None:
        code, outputs = self.run_select(json.dumps({"sdk": {"version": "latest"}}), "")
        self.assertNotEqual(code, 0)
        self.assertEqual(outputs, [])
        self.assertIn(
            "::error::The global.json sdk.version must start with an X.Y line", self.last_stdout
        )

    def test_comments_are_read_as_the_dotnet_host_reads_them(self) -> None:
        """The dotnet host accepts comments, so a file holding them still selects its line or the fallback."""
        fallback = [f"dotnet-version={baseline_line()[0]}.x"]
        commented = (
            '// the fleet line\n{"sdk": {"version": "11.0.100", // the TFM major\n'
            '"rollForward": /* floats */ "latestFeature"}}'
        )
        self.assertEqual(self.select(commented), ["global-json-file=global.json"])
        runner_only = '// MTP\n{"test": {"runner": "Microsoft.Testing.Platform"}}'
        self.assertEqual(self.select(runner_only), fallback)
        latin_1_comment = b'// caf\xe9\n{"sdk": {"version": "11.0.100"}}'
        self.assertEqual(self.select(latin_1_comment), ["global-json-file=global.json"])
        byte_order_mark = '\ufeff{"sdk": {"version": "11.0.100"}}'
        self.assertEqual(self.select(byte_order_mark), ["global-json-file=global.json"])
        slashes_in_a_string = (
            '{"sdk": {"version": "11.0.100"}, "note": "see https://example.test/a,}"}'
        )
        self.assertEqual(self.select(slashes_in_a_string), ["global-json-file=global.json"])

    def test_a_global_json_both_parsers_do_not_accept_falls_back_with_a_warning(self) -> None:
        """A passed file has to parse for the dotnet host and for setup-dotnet's JSON5 read alike.

        So a trailing comma, which JSON5 accepts and the host rejects, falls back too.
        """
        fallback = f"{baseline_line()[0]}.x"
        self.assertEqual(self.select("{not json"), [f"dotnet-version={fallback}"])
        self.assertIn("::warning::global.json could not be read", self.last_stdout)
        self.assertIn(f"so this installs the {fallback} fallback.", self.last_stdout)
        trailing_comma = '{"sdk": {"version": "11.0.100",}}'
        self.assertEqual(self.select(trailing_comma), [f"dotnet-version={fallback}"])
        headed = '/* the fleet\n   SDK line\n*/\n{"sdk":\n {"version": "11.0.100",}}'
        self.assertEqual(self.select(headed), [f"dotnet-version={fallback}"])
        self.assertIn(": line 5 column", self.last_stdout)

    def test_every_hub_sdk_step_selects_the_line_one_way(self) -> None:
        """Each hub step installing the SDK reaches the shared action, which alone pins setup-dotnet.

        The two release defaults carry no SDK step of their own. The release task runs the shared
        action ahead of each, under the condition that selects the default.
        """
        hub_files = [
            *(REPO / ".github/workflows").glob("*.yml"),
            *(REPO / ".github/actions").glob("*/action.yml"),
        ]
        self.assertIn(self.ACTION, hub_files)
        for path in hub_files:
            if path != self.ACTION:
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("actions/setup-dotnet@", text, path.relative_to(REPO))
        # The action reads global.json from the workspace, so it must come after the checkout.
        # An action step placed ahead of the checkout finds no global.json and installs the fallback line.
        users = []
        for path in (REPO / ".github/workflows").glob("*.yml"):
            for job, body in job_texts(path.read_text(encoding="utf-8")).items():
                use = body.find("uses: $/.github/actions/dotnet-sdk")
                if use != -1:
                    users.append(f"{path.name}:{job}")
                    checkout = body.find("- name: Checkout code step")
                    self.assertTrue(0 <= checkout < use, f"{path.name}:{job}")
        self.assertGreaterEqual(len(users), 6, users)
        release = (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        for job, default in (
            ("dotnet-publish", "Run hub dotnet-publish default step"),
            ("build-nuget", "Run hub build-nuget default step"),
        ):
            with self.subTest(job=job):
                steps = job_texts(release)[job]
                setup = yaml_step(steps, "Setup .NET SDK step")
                self.assertEqual(yaml_value(setup, "uses"), "$/.github/actions/dotnet-sdk")
                self.assertEqual(
                    yaml_value(setup, "if"), yaml_value(yaml_step(steps, default), "if")
                )
                self.assertLess(steps.index("Setup .NET SDK step"), steps.index(default))


class DotnetBaselineLiteralCase(unittest.TestCase):
    """Each literal naming the .NET line outside global.json moves with the baseline."""

    PUBLISH = REPO / "catalog/snippets/workflows/publish-release.yml"
    DEVCONTAINER = REPO / "catalog/snippets/devcontainer/dotnet/devcontainer.json"
    DOC = REPO / "docs/devcontainer.md"

    @staticmethod
    def publish_failures(workflow: str) -> list[str]:
        """What is wrong with the publish-nuget job's SDK step in `workflow`, empty where it reads global.json."""
        job = job_texts(workflow)["publish-nuget"]
        setup = yaml_step(job, "Setup .NET SDK step")
        failures = []
        names: list[str] = re.findall(r"(?m)^ *- name: (.+)$", job)
        checkout = "Checkout global.json step"
        if checkout not in names:
            failures.append("has no checkout step for global.json")
        else:
            step = yaml_step(job, checkout)
            if not (yaml_value(step, "uses") or "").startswith("actions/checkout@"):
                failures.append("checkout step does not use actions/checkout")
            if yaml_value(step, "with", "sparse-checkout") != "/global.json":
                failures.append("checkout step does not sparse-check-out /global.json")
            if yaml_value(step, "with", "path") is not None:
                failures.append("checkout step writes outside the workspace root")
        downloads = [n for n in names if "uses: actions/download-artifact@" in yaml_step(job, n)]
        if len(downloads) != 1:
            failures.append("has no single download-artifact step")
        elif checkout in names and names.index(checkout) > names.index(downloads[0]):
            failures.append("checks out after the download, which empties the downloaded files")
        if yaml_value(setup, "with", "dotnet-version") is not None:
            failures.append("carries a dotnet-version literal")
        if yaml_value(setup, "with", "global-json-file") != "global.json":
            failures.append("does not read global-json-file: global.json")
        return failures

    @staticmethod
    def image_failures(text: str, major: int) -> list[str]:
        """What is wrong with the devcontainer image line in `text` for baseline line `major`."""
        image = f"mcr.microsoft.com/devcontainers/dotnet:2-{major}.0"
        return [] if f'"image": "{image}"' in text else [f"image is not {image}"]

    @staticmethod
    def doc_failures(text: str, major: int) -> list[str]:
        """What is wrong with the devcontainer doc's .NET literals in `text` for baseline line `major`."""
        image = f"mcr.microsoft.com/devcontainers/dotnet:2-{major}.0"
        failures = []
        row = next((line for line in text.splitlines() if "devcontainer/dotnet/" in line), "")
        if f"`{image}`" not in row:
            failures.append(f"table row does not name {image}")
        if f".NET {major} SDK" not in row:
            failures.append(f"table row does not name .NET {major} SDK")
        if not re.search(rf"(?m)^dotnet --version\s+# {major}\.x$", text):
            failures.append(f"dotnet --version comment does not name {major}.x")
        return failures

    def test_the_publish_snippet_reads_the_repository_line(self) -> None:
        workflow = self.PUBLISH.read_text(encoding="utf-8")
        self.assertEqual(
            self.publish_failures(workflow),
            [],
            f"{self.PUBLISH.relative_to(REPO)}: publish-nuget has to read global.json, not name a line",
        )

    def test_the_devcontainer_image_is_the_baseline_line(self) -> None:
        major = baseline_line()[0]
        self.assertEqual(
            self.image_failures(self.DEVCONTAINER.read_text(encoding="utf-8"), major),
            [],
            f"{self.DEVCONTAINER.relative_to(REPO)} has to move with the global.json baseline",
        )

    def test_the_devcontainer_doc_names_the_baseline_line(self) -> None:
        major = baseline_line()[0]
        self.assertEqual(
            self.doc_failures(self.DOC.read_text(encoding="utf-8"), major),
            [],
            f"{self.DOC.relative_to(REPO)} has to move with the global.json baseline",
        )

    def test_a_literal_that_lags_the_baseline_fails(self) -> None:
        """Each check fails on a constructed copy whose literal names another line."""
        major = baseline_line()[0]
        lagging = major - 1
        workflow = self.PUBLISH.read_text(encoding="utf-8")
        pinned = workflow.replace("global-json-file: global.json", f"dotnet-version: {major}.x")
        self.assertEqual(pinned.count(f"dotnet-version: {major}.x"), 1)
        self.assertEqual(
            self.publish_failures(pinned),
            [
                "carries a dotnet-version literal",
                "does not read global-json-file: global.json",
            ],
        )
        self.assertEqual(
            self.publish_failures(workflow.replace("Checkout global.json step", "Checkout step")),
            ["has no checkout step for global.json"],
        )
        download = re.search(
            r"      - name: Download build artifacts step\n(?:        .*\n)+", workflow
        )
        checkout = re.search(
            r"      - name: Checkout global.json step\n(?:        .*\n)+", workflow
        )
        assert download is not None
        assert checkout is not None
        misordered = workflow.replace(checkout.group(0), "").replace(
            download.group(0),
            download.group(0).replace("Download build", "Fetch build") + checkout.group(0),
        )
        self.assertEqual(
            self.publish_failures(misordered),
            ["checks out after the download, which empties the downloaded files"],
        )
        wrong_file = workflow.replace(
            "sparse-checkout: /global.json", "sparse-checkout: /other.json"
        )
        self.assertEqual(
            self.publish_failures(wrong_file),
            ["checkout step does not sparse-check-out /global.json"],
        )
        moved = workflow.replace(
            "persist-credentials: false", "path: src\n          persist-credentials: false", 1
        )
        self.assertEqual(
            self.publish_failures(moved), ["checkout step writes outside the workspace root"]
        )
        image = self.DEVCONTAINER.read_text(encoding="utf-8").replace(
            f"dotnet:2-{major}.0", f"dotnet:2-{lagging}.0"
        )
        self.assertEqual(
            self.image_failures(image, major),
            [f"image is not mcr.microsoft.com/devcontainers/dotnet:2-{major}.0"],
        )
        doc = (
            self.DOC.read_text(encoding="utf-8")
            .replace(f"dotnet:2-{major}.0", f"dotnet:2-{lagging}.0")
            .replace(f".NET {major} SDK", f".NET {lagging} SDK")
            .replace(f"# {major}.x", f"# {lagging}.x")
        )
        self.assertEqual(len(self.doc_failures(doc, major)), 3)


class PythonVersionLineCase(unittest.TestCase):
    """The hub's Python steps run the line the caller's root .python-version selects, else the fallback."""

    ACTION = REPO / ".github/actions/python-version/action.yml"
    BASELINE = REPO / "catalog/snippets/devcontainer/python/devcontainer.json"
    CARRIED = REPO / "catalog/snippets/configs/.python-version"
    SELECT = "Select Python version step"
    last_stdout = ""
    last_stderr = ""

    def select(self, python_version: str | None, require: str = "false") -> tuple[int, list[str]]:
        """The exit and outputs of the selection step in a workspace holding `python_version`, or none.

        The step's own stdout, where its workflow commands go, is kept in `last_stdout`, and its
        stderr in `last_stderr`.
        """
        content = None if python_version is None else python_version.encode("utf-8")
        code, self.last_stdout, self.last_stderr, outputs = run_selection_step(
            self.ACTION, self.SELECT, ".python-version", content, {"REQUIRE": require}
        )
        return code, outputs

    def baseline(self) -> str:
        """The Python line the devcontainer snippet's image tag names, read by pattern since the file is JSONC."""
        text = self.BASELINE.read_text(encoding="utf-8")
        line = re.search(
            r'"image": "mcr\.microsoft\.com/devcontainers/python:\d+-(\d+\.\d+)-\w+"', text
        )
        assert line is not None, self.BASELINE
        return line.group(1)

    def test_the_fallback_is_the_baseline_line(self) -> None:
        code, outputs = self.select(None)
        self.assertEqual((code, outputs), (0, [f"version={self.baseline()}"]), self.last_stderr)
        self.assertEqual("", self.last_stdout)
        self.assertEqual(
            f"{outputs[0].removeprefix('version=')}\n", self.CARRIED.read_text(encoding="utf-8")
        )

    def test_the_first_request_line_is_read(self) -> None:
        self.assertEqual(self.select("3.13\n"), (0, ["selected=3.13", "version=3.13"]))
        self.assertEqual(
            self.select("# the line\n\n  3.15  \r\n3.13\n"), (0, ["selected=3.15", "version=3.15"])
        )
        self.assertEqual(self.select("3.12"), (0, ["selected=3.12", "version=3.12"]))
        self.assertEqual("", self.last_stdout)

    def test_a_file_naming_no_line_fails(self) -> None:
        for text in ("", "# only a comment\n", "3.14.1\n", "3.13t\n", "cpython@3.14\n", "3\n"):
            with self.subTest(text=text):
                self.assertEqual(self.select(text), (1, []))
                self.assertIn(
                    "::error::The root .python-version names no X.Y line", self.last_stdout
                )

    def test_a_required_selector_that_is_missing_fails(self) -> None:
        self.assertEqual(self.select(None, require="true"), (1, []))
        self.assertIn("::error::No root .python-version selects a Python line", self.last_stdout)
        self.assertIn("Toolchain Versions", self.last_stdout)

    def test_a_required_selector_that_is_present_passes(self) -> None:
        self.assertEqual(self.select("3.13\n", "true"), (0, ["selected=3.13", "version=3.13"]))

    def test_a_caller_that_cannot_tell_takes_the_fallback_silently(self) -> None:
        self.assertEqual(self.select(None, "false"), (0, [f"version={self.baseline()}"]))
        self.assertEqual("", self.last_stdout)

    def test_each_python_job_reaches_the_selection(self) -> None:
        """Validate's jobs and the PyPI release build each run the action after a checkout that holds the file."""
        validate = (REPO / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        jobs = job_texts(validate)
        builder = jobs["test-matrix"]
        checkout = yaml_step(builder, "Checkout code step")
        self.assertIsNone(yaml_value(checkout, "if"))
        resolved = "${{ inputs.python-versions || format('[\"{0}\"]', steps.python-version.outputs.version) }}"
        for job, steps, condition in (
            (
                "test-matrix",
                (
                    "Validate python-versions input step",
                    "Validate first python-versions entry step",
                    "Build unit-test matrix step",
                ),
                "${{ inputs.python-versions == '' || steps.python-directories.outputs.any == 'true' }}",
            ),
            ("lint", (), "steps.python.outputs.any == 'true'"),
        ):
            with self.subTest(job=job):
                body = jobs[job]
                select = yaml_step(body, self.SELECT)
                self.assertEqual("$/.github/actions/python-version", yaml_value(select, "uses"))
                self.assertEqual(condition, yaml_value(select, "if"))
                self.assertLess(
                    body.index("- name: Checkout code step"), body.index(f"- name: {self.SELECT}")
                )
                for step in steps:
                    self.assertLess(
                        body.index(f"- name: {self.SELECT}"), body.index(f"- name: {step}")
                    )
                    self.assertEqual(
                        resolved, yaml_value(yaml_step(body, step), "env", "PYTHON_VERSIONS")
                    )
        self.assertLess(
            builder.index("- name: Resolve Python directories step"),
            builder.index(f"- name: {self.SELECT}"),
        )
        self.assertEqual("'false'", yaml_value(yaml_step(builder, self.SELECT), "with", "require"))
        self.assertEqual(
            "'true'", yaml_value(yaml_step(jobs["lint"], self.SELECT), "with", "require")
        )
        self.assertIn("      versions: ${{ steps.build.outputs.versions }}\n", builder)

        release = job_texts(
            (REPO / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        )
        pypi = release["build-pypi"]
        default = "Run hub build-pypi default step"
        select = yaml_step(pypi, self.SELECT)
        self.assertEqual("$/.github/actions/python-version", yaml_value(select, "uses"))
        self.assertEqual(yaml_value(select, "if"), yaml_value(yaml_step(pypi, default), "if"))
        self.assertLess(pypi.index(self.SELECT), pypi.index(default))
        self.assertEqual(
            "${{ steps.python-version.outputs.selected }}",
            yaml_value(yaml_step(pypi, default), "with", "python-version"),
        )
        self.assertEqual("'true'", yaml_value(select, "with", "require"))
        build = (REPO / ".github/actions/pypi-build-default/action.yml").read_text(encoding="utf-8")
        self.assertEqual(
            "${{ inputs.python-version }}",
            yaml_value(yaml_step(build, "Setup uv step"), "with", "python-version"),
        )
        self.assertEqual("true", yaml_value(build, "inputs", "python-version", "required"))
        self.assertIsNone(yaml_value(build, "inputs", "python-version", "default"))


if __name__ == "__main__":
    unittest.main()
