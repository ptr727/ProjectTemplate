#!/usr/bin/env python3
"""Drive audit_repo against a faked gh, for what only a whole run of it shows."""

from __future__ import annotations

import base64
import pathlib
import sys
import unittest
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_release_trigger
import resolve_secrets
import secret_names
import validate

SLUG = "owner/Fixture"
ENTRY = {
    "name": "Fixture",
    "url": f"https://github.com/{SLUG}",
    "status": "cataloged",
    "types": ["python"],
    "hasDevelop": False,
}
CARRIED = {"pyproject.toml", "tests/test_a.py"}
HEAD_SHA = "c0ffee"
HEAD = {"commit": {"sha": HEAD_SHA, "commit": {"tree": {"sha": "feed"}}}}
CODECOV = {
    "path": ".codecov.yml",
    "appliesTo": ["python"],
}


class GhReadRetryCase(unittest.TestCase):
    """`gh()` is a GET, so a transport reset reads it again."""

    def test_a_reset_read_is_read_again(self) -> None:
        transport = validate.scripts_module("gh_graphql")
        run = mock.MagicMock(
            side_effect=[(1, "", "connection reset by peer"), (0, '{"login": "owner"}', "")]
        )
        with (
            mock.patch.object(transport, "run_subprocess", run),
            mock.patch("time.sleep") as sleep,
        ):
            self.assertEqual(audit.gh("user"), {"login": "owner"})
        self.assertEqual((run.call_count, sleep.call_count), (2, 1))


class FakeGh:
    """The REST reads audit_repo makes, answered for a repository carrying exactly `tree`.

    An unanticipated read fails the test rather than answering. A guessed answer could steer
    audit_repo past the loop under test while still reading as a pass. A path in `moved` is one a
    push deleted after the tree was listed, so it resolves at the head commit and nowhere else.
    """

    def __init__(
        self,
        tree: set[str],
        modes: dict[str, str] | None = None,
        unread: frozenset[str] = frozenset(),
        texts: dict[str, str] | None = None,
        moved: frozenset[str] = frozenset(),
    ) -> None:
        self.tree = tree
        self.modes = modes or {}
        self.unread = unread
        self.texts = texts or {}
        self.moved = moved
        self.paths: list[str] = []

    def __call__(self, path: str, ok404: bool = False) -> Any:
        self.paths.append(path)
        base = path.split("?", 1)[0]
        if base == f"repos/{SLUG}":
            return {"private": False, "default_branch": "main"}
        if base.startswith(f"repos/{SLUG}/branches/"):
            return HEAD
        if base == f"repos/{SLUG}/rulesets":
            return []
        if base.endswith("/secrets"):
            return {"secrets": []}
        if base.startswith(f"repos/{SLUG}/git/trees/"):
            blobs = [
                {"path": p, "type": "blob", "sha": "0", "mode": self.modes.get(p, "100644")}
                for p in sorted(self.tree)
            ]
            return {"tree": blobs, "truncated": False}
        if base.startswith(f"repos/{SLUG}/contents/"):
            name = base.split("/contents/", 1)[1]
            if name in self.unread or (name in self.moved and path != f"{base}?ref={HEAD_SHA}"):
                if ok404:
                    return None
                raise RuntimeError(f"gh api {path}: HTTP 404")
            if name in self.tree:
                text = self.texts.get(name, "x\n").encode()
                return {"encoding": "base64", "content": base64.b64encode(text).decode()}
            children = {
                p[len(name) + 1 :].split("/")[0] for p in self.tree if p.startswith(f"{name}/")
            }
            if children:
                return [{"name": c, "path": f"{name}/{c}"} for c in sorted(children)]
            if ok404:
                return None
        raise AssertionError(f"unexpected gh read: {path}")


def run_audit(
    tree: set[str],
    modes: dict[str, str] | None = None,
    unread: frozenset[str] = frozenset(),
    hub: frozenset[str] = frozenset(),
    texts: dict[str, str] | None = None,
    moved: frozenset[str] = frozenset(),
    gaps: tuple[dict[str, Any], ...] = (),
) -> tuple[list[tuple[str, str]], FakeGh]:
    """Audit a Python repository carrying `tree`, where a test module makes .codecov.yml owed.

    The hub's tracked paths come from a fetch of its origin. Answering them with `hub` keeps the
    run offline and leaves the checkout the suite runs in untouched. The repo-owned trees and the
    gap ledger are the shipped declarations, so a test reads the exclusions the real audit applies.
    """
    spec = {
        "registry": {"repos": [ENTRY], "defaults": {}},
        "settings": audit.load("repo-config/settings.json"),
        "secrets": audit.load("spec/secrets.json"),
        "files": {
            "baseline": [CODECOV],
            "repoOwnedTrees": audit.load("spec/files.json")["repoOwnedTrees"],
        },
        "divergences": audit.load("spec/divergences.json"),
    }
    spec["divergences"]["gaps"] = [*spec["divergences"]["gaps"], *gaps]
    fake = FakeGh(tree, modes, unread, {"pyproject.toml": "[tool.ruff]\n", **(texts or {})}, moved)
    with (
        mock.patch.object(audit, "gh", fake),
        mock.patch.object(audit, "hub_tracked", lambda rev=None: hub),
        mock.patch.object(resolve_secrets, "read_names", lambda *_: []),
    ):
        findings, _ = audit.audit_repo(ENTRY, spec)
    return findings, fake


class AuditRepoCodecovNameCase(unittest.TestCase):
    """audit_repo reads the Codecov configuration at `.codecov.yml`, the one name the fleet accepts."""

    ABSENT = ("LETTER", "file: .codecov.yml absent on main (verify intent per AUDIT.md section 7)")

    def test_a_repository_holding_the_dotfile_carries_the_file(self) -> None:
        findings, fake = run_audit(CARRIED | {".codecov.yml"})

        self.assertIn(f"repos/{SLUG}/contents/.codecov.yml?ref={HEAD_SHA}", fake.paths)
        self.assertNotIn(self.ABSENT, findings)

    def test_a_repository_holding_only_the_bare_name_is_reported(self) -> None:
        """Codecov would read the bare name, but the fleet accepts only the dotfile."""
        findings, fake = run_audit(CARRIED | {"codecov.yml"})

        self.assertIn(self.ABSENT, findings)
        self.assertFalse([p for p in fake.paths if "/contents/codecov.yml" in p])


class AuditRepoNamingCase(unittest.TestCase):
    """audit_repo hands the tree it read, modes included, to the file-naming and secret-stem checks.

    Each check's own cases are covered by tests/test_audit_helpers.py, so what this adds is the call
    site: the modes reaching the file-naming check, and its shebang read going to the audited head.
    """

    def naming_findings(self, findings: list[tuple[str, str]]) -> list[str]:
        return [
            text for _, text in findings if text.startswith(("file-naming:", "runtime-secrets:"))
        ]

    def test_a_conforming_tree_reports_no_naming_finding(self) -> None:
        tree = CARRIED | {
            ".codecov.yml",
            "scripts/sync-tools.sh",
            ".secrets/db_root_password.example",
        }
        findings, fake = run_audit(tree, {"scripts/sync-tools.sh": "100755"})

        self.assertEqual(self.naming_findings(findings), [])
        self.assertFalse([p for p in fake.paths if "/contents/scripts/" in p])

    def test_each_non_conforming_shape_is_reported(self) -> None:
        tree = CARRIED | {
            ".codecov.yml",
            "scripts/Fetch-Report.py",
            "bin/Run_Backup",
            ".secrets/Db_Root_Password.example",
        }
        findings, fake = run_audit(tree, {"bin/Run_Backup": "100755"})

        self.assertIn(f"repos/{SLUG}/contents/bin/Run_Backup?ref={HEAD_SHA}", fake.paths)
        self.assertEqual(
            self.naming_findings(findings),
            [
                (
                    'file-naming: 1 file(s) break CODESTYLE.md "Script and Utility File Names". '
                    "Rename each, or where a tool or platform fixes the name, record a driftNote "
                    "naming (filenaming.scripts) and the path as a code span: scripts/Fetch-Report.py"
                ),
                (
                    "file-naming: 1 file(s) the per-extension patterns cannot decide, judge each by "
                    'hand against CODESTYLE.md "Script and Utility File Names": bin/Run_Backup '
                    "(an executable with no shebang)"
                ),
                (
                    "runtime-secrets: 1 env or secret file(s) break the env and secret file rule "
                    'of CODESTYLE.md "Script and Utility File Names", or are a .txt or bare .env '
                    'file in a secrets directory, which GOVERNANCE.md "Repo-Scoped Secrets" rules '
                    "out: .secrets/Db_Root_Password.example"
                ),
            ],
        )

    def test_a_bare_secrets_directory_is_read_from_the_tracked_files_naming_it(self) -> None:
        """The issue's constructed case: nothing under secrets/ is tracked, so the audited head's files are read."""
        texts = {
            ".gitignore": "secrets/\n",
            ".vscode/launch.json": (
                '{"args": ["--token-file=${workspaceFolder}/secrets/app_token.txt"]}\n'
            ),
        }
        findings, fake = run_audit(CARRIED | {".codecov.yml"} | set(texts), texts=texts)

        self.assertIn(f"repos/{SLUG}/contents/.vscode/launch.json?ref={HEAD_SHA}", fake.paths)
        self.assertEqual(
            self.naming_findings(findings),
            [
                (
                    "runtime-secrets: 1 env or secret file(s) break the env and secret file rule "
                    'of CODESTYLE.md "Script and Utility File Names", or are a .txt or bare .env '
                    'file in a secrets directory, which GOVERNANCE.md "Repo-Scoped Secrets" rules '
                    "out: secrets/app_token.txt (named in .vscode/launch.json)"
                ),
                (
                    "runtime-secrets: 2 tracked file(s) name or sit in a secrets directory not "
                    'named .secrets/, which GOVERNANCE.md "Repo-Scoped Secrets" rules out. Rename '
                    "it .secrets/ and update each: .gitignore, .vscode/launch.json"
                ),
            ],
        )

    def test_a_failed_shebang_read_raises_rather_than_reading_as_undecided(self) -> None:
        """The tree listed the path as a blob, so a 404 reading it is a failed read, not an absent file."""
        tree = CARRIED | {".codecov.yml", "bin/Run_Backup"}

        with self.assertRaises(RuntimeError):
            run_audit(tree, {"bin/Run_Backup": "100755"}, frozenset({"bin/Run_Backup"}))


class AuditRepoHeadCommitCase(unittest.TestCase):
    """audit_repo reads content at the head commit it listed the tree at, not at the branch name.

    A push landing between the two reads would otherwise answer a listed path with a 404. A read
    that treats a 404 as a failure would then turn the whole repository's result into one ERROR.
    """

    def test_a_path_deleted_after_the_tree_was_listed_is_still_judged(self) -> None:
        tree = CARRIED | {".codecov.yml", "bin/Run_Backup"}
        findings, fake = run_audit(
            tree, {"bin/Run_Backup": "100755"}, moved=frozenset({"bin/Run_Backup", ".codecov.yml"})
        )

        self.assertEqual([kind for kind, _ in findings if kind == "ERROR"], [])
        self.assertIn(f"repos/{SLUG}/contents/bin/Run_Backup?ref={HEAD_SHA}", fake.paths)
        self.assertTrue(
            any("bin/Run_Backup (an executable with no shebang)" in text for _, text in findings),
            findings,
        )
        self.assertEqual(
            [text for _, text in findings if text.startswith("file: .codecov.yml")], []
        )

    def test_every_content_read_names_the_head_commit(self) -> None:
        _, fake = run_audit(CARRIED | {".codecov.yml", "cspell.json", ".github/dependabot.yml"})

        contents = [p for p in fake.paths if "/contents/" in p or "/commits?" in p]
        self.assertTrue(contents)
        self.assertEqual(
            [
                p
                for p in contents
                if not p.endswith((f"ref={HEAD_SHA}", f"sha={HEAD_SHA}&per_page=1"))
            ],
            [],
        )


class AuditRepoDevcontainerEcosystemCase(unittest.TestCase):
    """audit_repo owes the devcontainers ecosystem for a .devcontainer/ directory or a root .devcontainer.json."""

    DECLARED = ".github/dependabot.yml"

    def ecosystem_findings(self, ecosystems: str, config: str = ".devcontainer.json") -> list[str]:
        texts = {self.DECLARED: f"updates:\n{ecosystems}"}
        tree = CARRIED | {".codecov.yml", self.DECLARED, config}
        findings, _ = run_audit(tree, texts=texts)
        return [text for _, text in findings if text.startswith("dependabot:")]

    def test_a_root_devcontainer_file_without_the_ecosystem_is_reported(self) -> None:
        got = self.ecosystem_findings("  - package-ecosystem: uv\n")

        self.assertEqual(len(got), 1, got)
        self.assertIn("devcontainers ecosystem not declared though .devcontainer.json", got[0])

    def test_a_devcontainer_directory_without_the_ecosystem_is_reported(self) -> None:
        got = self.ecosystem_findings(
            "  - package-ecosystem: uv\n", ".devcontainer/devcontainer.json"
        )

        self.assertEqual(len(got), 1, got)
        self.assertIn(
            "devcontainers ecosystem not declared though .devcontainer is present", got[0]
        )

    def test_a_root_devcontainer_file_with_the_ecosystem_is_clean(self) -> None:
        """The control, showing the missing declaration is what drew the finding above."""
        self.assertEqual(self.ecosystem_findings("  - package-ecosystem: devcontainers\n"), [])


class AuditRepoHubOnlyCase(unittest.TestCase):
    """audit_repo leaves a carrier's own test module out of the hub-only check.

    The hub's tests are never carried, so a carrier's file at a hub test path is a collision.
    Reporting it would ask for the deletion of that repo's own suite.
    """

    HUB = frozenset({"tests/test_a.py", "tools/hub_tool.py"})

    def hub_only_findings(self, findings: list[tuple[str, str]]) -> list[str]:
        return [text for _, text in findings if text.startswith("hub-only:")]

    def test_a_test_module_sharing_a_hub_test_name_is_not_reported(self) -> None:
        findings, _ = run_audit(CARRIED | {".codecov.yml"}, hub=self.HUB)

        self.assertEqual(self.hub_only_findings(findings), [])

    def test_a_hub_only_path_outside_tests_is_still_reported(self) -> None:
        """The control, showing the check under test ran and reports a hub-only path it sees."""
        findings, _ = run_audit(CARRIED | {".codecov.yml", "tools/hub_tool.py"}, hub=self.HUB)

        hub_only = self.hub_only_findings(findings)
        self.assertTrue(
            any(text.startswith("hub-only: tools/hub_tool.py ") for text in hub_only), hub_only
        )

    def retired_claude_md_findings(self, copy: str) -> list[str]:
        """The hub-only findings for a carried CLAUDE.md holding `copy`, against one LF hub revision."""
        history = mock.Mock(return_value=["@AGENTS.md\n"])
        with mock.patch.object(audit, "git_file_history", history):
            findings, _ = run_audit(
                CARRIED | {".codecov.yml", "CLAUDE.md"}, hub=self.HUB, texts={"CLAUDE.md": copy}
            )
        history.assert_called_once_with("CLAUDE.md")
        return [t for t in self.hub_only_findings(findings) if "CLAUDE.md" in t]

    def test_a_retired_copy_matching_a_past_hub_version_is_deleted(self) -> None:
        """A CRLF copy of an LF hub revision still matches, as the verbatim stale check holds."""
        self.assertEqual(
            self.retired_claude_md_findings("@AGENTS.md\r\n"),
            [
                "hub-only: delete this repo's CLAUDE.md - the fleet retired it, nothing replaces it, and this copy matches a past hub version (spec/divergences.json 'gaps' records why)"
            ],
        )

    def test_a_retired_copy_matching_no_past_hub_version_goes_to_the_maintainer(self) -> None:
        """A copy the repository changed is never reported as one to delete."""
        self.assertEqual(
            self.retired_claude_md_findings("@AGENTS.md\nOur own rule.\n"),
            [
                "hub-only: CLAUDE.md - the fleet retired it, but this copy matches no past hub version, so report it to the maintainer rather than deleting it (spec/divergences.json 'gaps' records why)"
            ],
        )

    def test_an_unreadable_retired_copy_is_reported_unread(self) -> None:
        """A copy never read is neither a past hub version nor this repo's edit, so neither finding is made."""
        history = mock.Mock(return_value=["@AGENTS.md\n"])
        read_text = audit.Run.read_text

        def no_inline_content(run: audit.Run, path: str) -> str | None:
            """The contents API answers CLAUDE.md with no inline content, as for a blob too large to inline."""
            return None if path == "CLAUDE.md" else read_text(run, path)

        with (
            mock.patch.object(audit, "git_file_history", history),
            mock.patch.object(audit.Run, "read_text", no_inline_content),
        ):
            findings, _ = run_audit(CARRIED | {".codecov.yml", "CLAUDE.md"}, hub=self.HUB)
        history.assert_not_called()
        self.assertEqual(
            [t for t in self.hub_only_findings(findings) if "CLAUDE.md" in t],
            [
                "hub-only: could not read CLAUDE.md content on main to compare it with past hub versions (no inline content returned); verify by hand"
            ],
        )

    def test_a_scoped_keep_row_spares_that_repository_s_retired_copy(self) -> None:
        """The changed copy that would go to the maintainer is not reported once its keep is recorded."""
        keep = {
            "path": "CLAUDE.md",
            "disposition": "accepted",
            "reason": "kept",
            "repos": ["Fixture"],
        }
        other = {**keep, "repos": ["Another"]}
        for row, want in ((keep, 0), (other, 1)):
            with self.subTest(repos=row["repos"]):
                history = mock.Mock(return_value=["@AGENTS.md\n"])
                with mock.patch.object(audit, "git_file_history", history):
                    findings, _ = run_audit(
                        CARRIED | {".codecov.yml", "CLAUDE.md"},
                        hub=self.HUB,
                        texts={"CLAUDE.md": "@AGENTS.md\nOur own rule.\n"},
                        gaps=(row,),
                    )
                got = [t for t in self.hub_only_findings(findings) if "CLAUDE.md" in t]
                self.assertEqual(len(got), want, got)

    def test_a_retired_path_the_hub_still_hosts_is_reported_as_hosted(self) -> None:
        """The control for the case above, a retire path the hub tracks, which names the hub's copy."""
        findings, _ = run_audit(
            CARRIED | {".codecov.yml", "repo-config/configure.sh"},
            hub=self.HUB | frozenset({"repo-config/configure.sh"}),
        )

        hub_only = self.hub_only_findings(findings)
        self.assertEqual(
            [t for t in hub_only if "repo-config/configure.sh" in t],
            [
                "hub-only: delete this repo's repo-config/configure.sh - the hub hosts it and no repo carries it (spec/divergences.json 'gaps' records why, and what to reach instead)"
            ],
            hub_only,
        )

    def test_the_rendered_reviewer_configs_are_not_reported(self) -> None:
        """The hub renders these per repository and repo-config/configure.sh check judges them."""
        rendered = {".coderabbit.yaml", ".github/agent-policy.json", ".pr_agent.toml"}
        findings, _ = run_audit(
            CARRIED | {".codecov.yml"} | rendered, hub=self.HUB | frozenset(rendered)
        )

        self.assertEqual(self.hub_only_findings(findings), [])


class RepoTreeEmptyRootCase(unittest.TestCase):
    """A ground branch holding only an empty root commit is a tree with no file, not an unread one."""

    def test_the_empty_tree_is_read_as_holding_no_file_without_a_tree_read(self) -> None:
        reads: list[str] = []

        def gh(path: str, ok404: bool = False) -> Any:
            reads.append(path)
            if not ok404:
                raise AssertionError(f"a tree read must tolerate 404: {path}")
            return None

        empty_head = {"commit": {"commit": {"tree": {"sha": secret_names.EMPTY_TREE_SHA}}}}
        with mock.patch.object(audit, "gh", gh):
            self.assertEqual(audit.repo_tree_blobs(SLUG, empty_head), {})
            self.assertEqual(audit.repo_tree(SLUG, empty_head), set())
            self.assertIsNone(audit.repo_tree_blobs(SLUG, HEAD))
        self.assertEqual(reads, [f"repos/{SLUG}/git/trees/feed?recursive=1"])


TRIGGER_HELPERS = (
    audit._compose,
    audit._mapping,
    audit._plain,
    audit.workflow_events,
    audit._schedule_never_publishes,
)
DISPATCH_GATE = (
    "${{ github.event_name == 'workflow_dispatch' && needs.plan.outputs.publish == 'true' }}"
)


def publisher(
    model: str | None, on: str, publish_if: str = "${{ needs.plan.outputs.publish == 'true' }}"
) -> str:
    """A publisher stub whose first comment line names `model`, with the given `on:` body."""
    header = "" if model is None else f"# Publishing model: {model}.\n# The reason.\n"
    return (
        f"name: Publish\n\n{header}\non:\n{on}\njobs:\n"
        "  plan:\n    uses: o/h/.github/workflows/publish-plan-task.yml@x\n"
        f"  publish:\n    if: {publish_if}\n    uses: o/h/.github/workflows/build-release-task.yml@x\n"
    )


DISPATCH = "  workflow_dispatch:\n"
SCHEDULE = "  schedule:\n    - cron: '0 2 * * MON'\n"
PIN_PUSH = "  push:\n    branches: [main]\n    paths:\n      - 'upstream-version.json'\n"
CANONICAL = {
    "dispatch-only": (DISPATCH + SCHEDULE, DISPATCH_GATE),
    "scheduled": (DISPATCH + SCHEDULE, "${{ needs.plan.outputs.publish == 'true' }}"),
    "scheduled-upstream-pin": (DISPATCH + SCHEDULE + PIN_PUSH, "${{ true }}"),
    "bot-push": (DISPATCH + PIN_PUSH, "${{ true }}"),
}


def trigger_drift(model: str, text: str) -> list[str]:
    path = audit_release_trigger.PUBLISHER
    return [m for _, m in audit_release_trigger.findings(path, text, model, TRIGGER_HELPERS)]


TRIGGER_CHECK = audit.check_function(audit.registered_check("interface.release-trigger"))


class ReleaseTriggerCase(unittest.TestCase):
    """spec/audit_release_trigger.py reads a publisher against the publishing model the registry declares."""

    def test_each_model_s_own_shape_is_clean(self) -> None:
        for model, (on, gate) in CANONICAL.items():
            with self.subTest(model=model):
                self.assertEqual(trigger_drift(model, publisher(model, on, gate)), [])

    def test_a_publisher_of_another_model_is_drift(self) -> None:
        """Each model's shape read against every other model reports at least one finding."""
        for declared in CANONICAL:
            for shape, (on, gate) in CANONICAL.items():
                if shape != declared:
                    with self.subTest(declared=declared, shape=shape):
                        self.assertTrue(trigger_drift(declared, publisher(declared, on, gate)))

    def test_a_push_without_paths_is_drift(self) -> None:
        text = publisher("bot-push", DISPATCH + "  push:\n    branches: [main]\n")
        self.assertEqual(
            trigger_drift("bot-push", text),
            [
                "release-trigger: .github/workflows/publish-release.yml declares releaseTrigger bot-push, but its push carries no paths: filter of the shipped inputs"
            ],
        )

    def test_the_dispatch_gate_tells_a_retest_schedule_from_a_publishing_one(self) -> None:
        ungated = trigger_drift("dispatch-only", publisher("dispatch-only", DISPATCH + SCHEDULE))
        gated = trigger_drift(
            "scheduled", publisher("scheduled", DISPATCH + SCHEDULE, DISPATCH_GATE)
        )
        self.assertEqual(len(ungated), 1)
        self.assertIn("lacks the github.event_name == 'workflow_dispatch' gate", ungated[0])
        self.assertEqual(len(gated), 1)
        self.assertIn("carries the github.event_name == 'workflow_dispatch' gate", gated[0])

    def test_a_forbidden_push_does_not_also_read_as_a_missing_dispatch_gate(self) -> None:
        """A push makes every schedule read as publishing, so only the push is reported."""
        on = DISPATCH + SCHEDULE + PIN_PUSH
        found = trigger_drift("dispatch-only", publisher("dispatch-only", on, DISPATCH_GATE))
        self.assertEqual(len(found), 1)
        self.assertIn("its on: carries push", found[0])

    def test_a_pin_model_schedule_gated_on_a_dispatch_is_drift(self) -> None:
        """The pin push makes every schedule read as publishing, so the gate is judged without it."""
        on = DISPATCH + SCHEDULE + PIN_PUSH
        found = trigger_drift(
            "scheduled-upstream-pin", publisher("scheduled-upstream-pin", on, DISPATCH_GATE)
        )
        self.assertEqual(len(found), 1)
        self.assertIn("carries the github.event_name == 'workflow_dispatch' gate", found[0])

    def test_a_push_must_name_main_alone_and_list_its_paths(self) -> None:
        for push, wrong in (
            ("  push:\n    branches: [develop]\n    paths: ['a']\n", "branches other than [main]"),
            ("  push:\n    paths: ['a']\n", "branches other than [main]"),
            ("  push:\n    branches: [main]\n    paths: []\n", "no paths: filter"),
        ):
            with self.subTest(push=push):
                found = trigger_drift("bot-push", publisher("bot-push", DISPATCH + push))
                self.assertEqual(len(found), 1)
                self.assertIn(wrong, found[0])

    def test_a_pin_push_names_only_the_pin_file(self) -> None:
        for paths in (
            "['**']",
            "['upstream-version.json', 'src/**']",
            "['!docs/**']",
            "['pins/*.json']",
        ):
            with self.subTest(paths=paths):
                push = f"  push:\n    branches: [main]\n    paths: {paths}\n"
                on = DISPATCH + SCHEDULE + push
                found = trigger_drift(
                    "scheduled-upstream-pin", publisher("scheduled-upstream-pin", on, "${{ true }}")
                )
                self.assertEqual(len(found), 1)
                self.assertIn("name more than the one upstream pin file", found[0])

    def test_a_bot_push_may_name_several_paths_and_patterns(self) -> None:
        for paths in ("['a.json', 'b.json']", "['src/**']"):
            with self.subTest(paths=paths):
                push = f"  push:\n    branches: [main]\n    paths: {paths}\n"
                found = trigger_drift(
                    "bot-push", publisher("bot-push", DISPATCH + push, "${{ true }}")
                )
                self.assertEqual(found, [])

    def test_the_header_line_names_the_declared_model(self) -> None:
        for named, shown in ((None, "no model"), ("bot-push", "bot-push")):
            with self.subTest(named=named):
                found = trigger_drift("dispatch-only", publisher(named, DISPATCH))
                self.assertEqual(len(found), 1)
                self.assertIn(
                    f"first comment line names {shown}, expected '# Publishing model: dispatch-only.'",
                    found[0],
                )

    def test_only_the_publisher_at_interface_fidelity_with_a_known_model_is_read(self) -> None:
        bad = publisher(None, "  push:\n")
        path = audit_release_trigger.PUBLISHER
        for fidelity, where, model in (
            ("presence", path, "bot-push"),
            ("interface", ".github/workflows/other.yml", "bot-push"),
            ("interface", path, None),
        ):
            with self.subTest(fidelity=fidelity, where=where, model=model):
                baseline = {where: ({"fidelity": fidelity}, (), ())}
                run = mock.MagicMock(
                    content={where: bad}, entry={"releaseTrigger": model}, baseline=baseline
                )
                self.assertEqual(TRIGGER_CHECK(run, where), [])

    def test_the_hub_and_the_catalog_publishers_match_their_models(self) -> None:
        """The hub's own publisher matches its registry entry, and the catalog stub is a bot-push example."""
        root = pathlib.Path(audit.__file__).resolve().parent.parent
        registry = audit.load("registry/repos.json")
        hub = next(r for r in registry["repos"] if r["name"] == "ProjectTemplate")
        own = (root / audit_release_trigger.PUBLISHER).read_text(encoding="utf-8")
        stub = (root / "catalog/snippets/workflows/publish-release.yml").read_text(encoding="utf-8")
        self.assertEqual(trigger_drift(hub["releaseTrigger"], own), [])
        self.assertEqual(trigger_drift("bot-push", stub), [])

    def test_the_check_is_registered(self) -> None:
        ids = [c["id"] for c in audit.load("spec/checks.json")["checks"]]
        self.assertIn("interface.release-trigger", ids)
        self.assertIs(TRIGGER_CHECK.func, audit_release_trigger.check)


if __name__ == "__main__":
    unittest.main()
