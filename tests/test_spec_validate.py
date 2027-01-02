#!/usr/bin/env python3
"""Exercise carried-link portability checks against a crafted manifest."""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, ClassVar

import no_live_gh  # noqa: F401
from import_probe import import_delta

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spec"))
import audit
import secret_names
import validate
from git_env import without_git_location

CHECK_TYPES = {"types": {"python": {"checks": [{"id": "python.typed"}]}}, "crossCutting": {}}


class CheckRegistryCase(unittest.TestCase):
    """spec/checks.json's shape and the driftNote ids that must resolve against it."""

    def check(self, **fields: object) -> dict[str, object]:
        """A well-formed entry with `fields` over it, naming an audit.py function its scope can call."""
        base: dict[str, object] = {
            "id": "a.b",
            "family": "a",
            "description": "One line.",
            "spec": "spec/checks.json",
            "hub": True,
            "scope": "repo",
        }
        check = {**base, **fields}
        default = "check_branch_facts" if check["scope"] == "repo" else "check_files_presence"
        return {"function": default, **check}

    def errors(self, checks: list[object], notes: tuple[str, ...] = ()) -> list[str]:
        repos = {"repos": [{"name": "Widget", "driftNotes": list(notes)}]}
        return validate.check_registry_errors({"checks": checks}, CHECK_TYPES, repos)

    def test_the_shipped_registry_is_clean(self) -> None:
        self.assertEqual(
            validate.check_registry_errors(
                validate.load("spec/checks.json"),
                validate.load("spec/project-types.json"),
                validate.load("registry/repos.json"),
            ),
            [],
        )

    def test_each_malformed_field_is_reported(self) -> None:
        cases: list[tuple[str, list[object], str]] = [
            ("a duplicate id", [self.check(), self.check()], "more than once"),
            ("an undotted id", [self.check(id="flat")], "dotted lowercase"),
            ("a two-line description", [self.check(description="a\nb")], "one-line"),
            ("a spec that is no file", [self.check(spec="spec/none.json")], "not a file"),
            ("a string hub flag", [self.check(hub="yes")], "hub must be"),
            ("an unknown scope", [self.check(scope="tree")], "scope must be"),
            ("a string ground flag", [self.check(ground="no")], "ground must be"),
            (
                "a suppression naming no type",
                [self.check(suppression={"endsWithType": "rust"})],
                "endsWithType",
            ),
            ("a check that is no object", ["a.b"], "must be an object"),
            ("a file check with nothing read", [self.check(scope="file")], "no baseline check"),
            ("a misspelled key", [self.check(grond=False)], "unknown key(s) grond"),
            ("a module that does not exist", [self.check(module="audit_absent")], "not a file"),
            ("a module naming audit.py", [self.check(module="audit")], "leaving module out"),
            ("a module that is no name", [self.check(module="../audit")], "must name a spec/"),
            ("a function no module defines", [self.check(function="check_absent")], "not define"),
            ("a function that is no name", [self.check(function=["check"])], "identifier"),
            (
                "a derived function audit.py lacks",
                [{k: v for k, v in self.check().items() if k != "function"}],
                "'check_a_b', which spec/audit.py does not define",
            ),
            (
                "a function its module lacks",
                [self.check(module="audit_hooks", function="check_branch_facts")],
                "spec/audit_hooks.py does not define",
            ),
            ("helpers on spec/audit.py", [self.check(helpers=["gh"])], "only to a check naming"),
            (
                "helpers that are no list",
                [self.check(module="audit_floor", function="check", helpers="gh")],
                "must be a list",
            ),
            (
                "a helper audit.py does not define",
                [self.check(module="audit_pins", function="pin_age_findings", helpers=["hub"])],
                "no function spec/audit.py defines",
            ),
            (
                "a helper that is no parameter",
                [self.check(module="audit_hooks", function="helper_findings", helpers=["gh"])],
                "no parameter of helper_findings",
            ),
            (
                "a function of another scope's arity",
                [self.check(scope="baseline", function="check_branch_facts")],
                "must take the run, then the path",
            ),
            ("a list id", [self.check(id=["a.b"])], "dotted lowercase"),
            (
                "a list suppression type",
                [self.check(suppression={"endsWithType": []})],
                "endsWithType",
            ),
            (
                "a hub-skipped reader before a hub file check",
                [self.check(scope="baseline", hub=False), self.check(id="c.d", scope="file")],
                "in the hub's run",
            ),
            (
                "ground false on a file check",
                [self.check(scope="baseline"), self.check(id="c.d", scope="file", ground=False)],
                "applies only to a repo check",
            ),
        ]
        for label, checks, needle in cases:
            with self.subTest(label):
                errors = self.errors(checks)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(needle, errors[0])

    def test_a_check_takes_the_run_and_the_path_by_position_and_each_helper_by_keyword(
        self,
    ) -> None:
        run, path, gh = ("run", "positional"), ("path", "positional"), ("gh", "positional")
        defined = {
            "fits": [run, path, ("gh", "kwonly")],
            "fits_with_a_trailing_helper": [run, path, gh],
            "helper_before_path": [run, gh, path],
            "keyword_only_path": [run, gh, ("path", "kwonly")],
            "positional_only_helper": [("gh", "posonly"), run, path],
        }
        cases = [
            ("fits", None),
            ("fits_with_a_trailing_helper", None),
            ("helper_before_path", "must take the run, then the path"),
            ("keyword_only_path", "must take the run, then the path"),
            ("positional_only_helper", "positional-only"),
        ]

        def functions(module: str) -> dict[str, list[tuple[str, str]]]:
            return {"gh": []} if module == "audit" else defined

        for name, needle in cases:
            with self.subTest(name):
                check = self.check(scope="file", module="audit_x", function=name, helpers=["gh"])
                errors = validate.check_callable_errors(check, "c", functions)
                if needle is None:
                    self.assertEqual(errors, [])
                else:
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn(needle, errors[0])

    def test_an_unhashable_scope_is_reported_not_raised(self) -> None:
        for label, scope in (("a list", ["repo"]), ("an object", {"repo": 1})):
            with self.subTest(label):
                errors = self.errors([self.check(scope=scope, function="check_branch_facts")])
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("scope must be", errors[0])
                check = self.check(scope=scope, function="check_branch_facts")
                self.assertEqual(
                    validate.check_callable_errors(
                        check, "c", lambda _m: {"check_branch_facts": []}
                    ),
                    [],
                )

    def test_a_driftnote_id_resolves_against_the_registry_or_the_catalog(self) -> None:
        notes = ("Vendored (a.b).", "Typed (python.typed).", "Unknown (no.such-check).")
        errors = self.errors(
            [self.check(), self.check(id="c.d", suppression={"endsWithType": None})], notes
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("'no.such-check'", errors[0])

    def test_a_parenthesized_file_name_is_no_check_id(self) -> None:
        notes = (
            "Carries its own spell list (cspell.json) beyond the baseline.",
            "Pinned (a.b.yml) and (nuget.config).",
        )
        self.assertEqual(self.errors([self.check()], notes), [])
        self.assertEqual(validate.driftnote_check_ids(notes[0], lambda _c: False), [])

    def test_a_known_id_ending_in_an_extension_stays_an_id(self) -> None:
        checks: list[object] = [self.check(id="python.ruff.config")]
        self.assertEqual(self.errors(checks, ("Drift (python.ruff.config).",)), [])
        errors = self.errors(checks, ("Drift (python.ruff.confg).",))
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("'python.ruff.confg'", errors[0])

    def test_a_misspelled_id_still_fails_beside_a_file_name(self) -> None:
        errors = self.errors([self.check()], ("Spell list (cspell.json) and (a.bb).",))
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("'a.bb'", errors[0])


class CarriedRelativeLinkCase(unittest.TestCase):
    """A hub-valid relative link must also resolve after its section is carried."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.baseline = [
            {
                "path": "GOVERNANCE.md",
                "appliesTo": "*",
                "sections": [{"name": "Rule", "fidelity": "verbatim"}],
            },
            {"path": "WORKFLOW.md", "appliesTo": "*"},
        ]

    def write_governance(self, target: str) -> None:
        (self.root / "GOVERNANCE.md").write_text(
            f"# Governance\n\n## Rule\n\nRead [the contract]({target}).\n",
            encoding="utf-8",
        )

    def test_rejects_a_hub_only_relative_target(self) -> None:
        (self.root / "docs").mkdir()
        (self.root / "docs" / "hub-only.md").write_text("# Hub only\n", encoding="utf-8")
        self.write_governance("./docs/hub-only.md")

        self.assertEqual(
            validate.carried_link_errors(self.root, self.baseline),
            [
                (
                    "files.json: GOVERNANCE.md section 'Rule' links to relative target "
                    "'./docs/hub-only.md', which is not universally carried"
                )
            ],
        )

    def test_accepts_a_universally_carried_relative_target(self) -> None:
        self.write_governance("./WORKFLOW.md#contract")

        self.assertEqual(validate.carried_link_errors(self.root, self.baseline), [])

    def test_rejects_an_absolute_template_repository_target(self) -> None:
        self.write_governance(
            "https://github.com/ptr727/ProjectTemplate/blob/main/.github/workflows/publish-release.yml"
        )

        self.assertEqual(
            validate.carried_link_errors(self.root, self.baseline),
            [
                (
                    "files.json: GOVERNANCE.md section 'Rule' links to the template repository "
                    "at 'https://github.com/ptr727/ProjectTemplate/blob/main/.github/workflows/"
                    "publish-release.yml'"
                )
            ],
        )

    def test_rejects_the_template_repository_root_with_a_fragment(self) -> None:
        self.write_governance("https://github.com/ptr727/ProjectTemplate#readme")

        self.assertEqual(1, len(validate.carried_link_errors(self.root, self.baseline)))

    def test_ignores_markdown_syntax_inside_inline_code(self) -> None:
        (self.root / "GOVERNANCE.md").write_text(
            "# Governance\n\n## Rule\n\nStrip the `[text](url)` syntax.\n",
            encoding="utf-8",
        )

        self.assertEqual(validate.carried_link_errors(self.root, self.baseline), [])

    def test_ignores_relative_links_inside_fenced_code(self) -> None:
        (self.root / "GOVERNANCE.md").write_text(
            "# Governance\n\n## Rule\n\n~~~markdown\n[hub only](./docs/hub-only.md)\n~~~\n",
            encoding="utf-8",
        )

        self.assertEqual(validate.carried_link_errors(self.root, self.baseline), [])

    def test_reads_a_whole_file_declared_verbatim(self) -> None:
        self.write_governance("./docs/hub-only.md")
        baseline = [{"path": "GOVERNANCE.md", "fidelity": "verbatim", "whole": True}]

        self.assertEqual(
            validate.carried_link_errors(self.root, baseline),
            [
                (
                    "files.json: GOVERNANCE.md whole file links to relative target "
                    "'./docs/hub-only.md', which is not universally carried"
                )
            ],
        )

    def test_reads_a_reference_and_resolves_its_links_where_the_carried_file_lands(self) -> None:
        """A carrier writes the referenced snippet at the entry's path, so its links resolve from there."""
        (self.root / "snippets").mkdir()
        (self.root / "snippets" / "AUDIT.md").write_text(
            "# Audit\n\nRead [the contract](./WORKFLOW.md) and [this](./docs/hub-only.md).\n",
            encoding="utf-8",
        )
        self.write_governance("./WORKFLOW.md")
        baseline = [
            *self.baseline,
            {
                "path": "AUDIT.md",
                "fidelity": "intent",
                "reference": "snippets/AUDIT.md",
                "appliesTo": "*",
            },
        ]

        self.assertEqual(
            validate.carried_link_errors(self.root, baseline),
            [
                (
                    "files.json: snippets/AUDIT.md whole file links to relative target "
                    "'./docs/hub-only.md', which is not universally carried"
                )
            ],
        )

    def test_rejects_a_template_repository_link_in_a_carried_audit_snippet(self) -> None:
        (self.root / "snippets").mkdir()
        (self.root / "snippets" / "AUDIT.md").write_text(
            "# Audit\n\nSee <https://github.com/ptr727/ProjectTemplate>.\n", encoding="utf-8"
        )
        baseline = [
            {
                "path": "AUDIT.md",
                "fidelity": "intent",
                "reference": "snippets/AUDIT.md",
                "appliesTo": "*",
            }
        ]

        self.assertEqual(1, len(validate.carried_link_errors(self.root, baseline)))

    def test_accepts_a_universally_carried_reference_target(self) -> None:
        (self.root / "GOVERNANCE.md").write_text(
            "# Governance\n\n## Rule\n\nRead [the contract][contract].\n\n"
            "[contract]: ./WORKFLOW.md#contract\n",
            encoding="utf-8",
        )

        self.assertEqual(validate.carried_link_errors(self.root, self.baseline), [])

    def test_accepts_a_different_repository_with_the_template_name_as_a_prefix(self) -> None:
        (self.root / "GOVERNANCE.md").write_text(
            "# Governance\n\n## Rule\n\n"
            "Read [the related repository](https://github.com/ptr727/ProjectTemplate-fork).\n",
            encoding="utf-8",
        )

        self.assertEqual(validate.carried_link_errors(self.root, self.baseline), [])

    def test_rejects_a_hub_only_target_in_a_whole_intent_file(self) -> None:
        (self.root / "AUDIT.md").write_text(
            "# Audit\n\nRead [the registry](./registry/repos.json).\n",
            encoding="utf-8",
        )
        baseline = [{"path": "AUDIT.md", "fidelity": "intent", "appliesTo": "*"}]

        self.assertEqual(
            validate.carried_link_errors(self.root, baseline),
            [
                (
                    "files.json: AUDIT.md whole file links to relative target "
                    "'./registry/repos.json', which is not universally carried"
                )
            ],
        )

    def test_checks_an_explicit_whole_intent_file_that_also_lists_sections(self) -> None:
        (self.root / "AUDIT.md").write_text(
            "# Audit\n\nRead [the registry](./registry/repos.json).\n",
            encoding="utf-8",
        )
        baseline = [
            {
                "path": "AUDIT.md",
                "fidelity": "intent",
                "whole": True,
                "appliesTo": "*",
                "sections": [{"name": "Audit", "fidelity": "intent"}],
            }
        ]

        self.assertEqual(1, len(validate.carried_link_errors(self.root, baseline)))

    def test_rejects_an_autolink_to_the_template_repository(self) -> None:
        (self.root / "GOVERNANCE.md").write_text(
            "# Governance\n\n## Rule\n\nSee <https://github.com/ptr727/ProjectTemplate/issues>.\n",
            encoding="utf-8",
        )

        self.assertEqual(1, len(validate.carried_link_errors(self.root, self.baseline)))

    def test_reports_a_reference_link_and_its_definition_once(self) -> None:
        (self.root / "docs").mkdir()
        (self.root / "GOVERNANCE.md").write_text(
            "# Governance\n\n## Rule\n\nRead [the notes][notes].\n\n[notes]: ./docs/notes.md\n",
            encoding="utf-8",
        )

        self.assertEqual(1, len(validate.carried_link_errors(self.root, self.baseline)))

    def test_a_fenced_heading_opens_no_section(self) -> None:
        text = (
            "## Other\n\n```md\n## Rule\n[hub only](./docs/hub-only.md)\n```\n\n## Rule\n\nkept\n"
        )

        self.assertEqual(validate.markdown_section(text, "Rule"), "\nkept\n")


class SecretScopeCase(unittest.TestCase):
    """Every name a baseline, a mechanism, or a registry requiredSecrets list requires has a declared scope."""

    SECRETS: ClassVar[dict[str, Any]] = {
        "baseline": {"requires": ["BASE_ONE"], "forbids": []},
        "mechanisms": {"docker-hub": {"requires": ["DOCKER_ONE"], "forbids": []}},
        "secretScopes": {"BASE_ONE": "fleet", "DOCKER_ONE": "fleet", "REPO_ONE": "repository"},
    }
    REPOS: ClassVar[dict[str, Any]] = {
        "repos": [{"name": "Fixture", "requiredSecrets": ["REPO_ONE"]}]
    }

    def errors(self, secrets: dict[str, Any], repos: dict[str, Any] | None = None) -> list[str]:
        return validate.secret_scope_errors(secrets, self.REPOS if repos is None else repos)

    def test_the_shipped_spec_is_clean(self) -> None:
        self.assertEqual(
            validate.secret_scope_errors(
                validate.load("spec/secrets.json"), validate.load("registry/repos.json")
            ),
            [],
        )

    def test_a_fully_scoped_spec_is_clean(self) -> None:
        self.assertEqual(self.errors(self.SECRETS), [])

    def test_a_cataloged_name_with_an_underscore_or_a_dot_owing_a_repository_name_is_an_error(
        self,
    ) -> None:
        for name in ("Example_Repo", "Example.Repo"):
            with self.subTest(name=name):
                repos = {
                    "repos": [
                        {"name": name, "status": "cataloged", "requiredSecrets": ["REPO_ONE"]}
                    ]
                }
                errors = self.errors(self.SECRETS, repos)
                self.assertEqual(len(errors), 1)
                self.assertIn(f"registry entry {name}:", errors[0])

    def test_a_test_carrying_type_keeps_its_codecov_claim_with_no_tree_read(self) -> None:
        """Validate reads no tree, so a python repo owes its repository-scoped Codecov name regardless."""
        secrets = {
            **self.SECRETS,
            "mechanisms": {
                "codecov": {"requires": ["CODECOV_ONE"], "forbids": [], "stores": ["actions"]}
            },
            "typeMechanisms": {"python": "codecov"},
            "secretScopes": {**self.SECRETS["secretScopes"], "CODECOV_ONE": "repository"},
        }
        repos = {"repos": [{"name": "Example.Repo", "status": "cataloged", "types": ["python"]}]}
        errors = self.errors(secrets, repos)
        self.assertEqual(len(errors), 1)
        self.assertIn("registry entry Example.Repo:", errors[0])

    def test_a_cataloged_name_with_a_dot_owing_only_fleet_names_is_clean(self) -> None:
        """A repository owing only fleet-scoped names needs no repository name field."""
        # The baseline is given a store, so a fleet row is planned and its stray is actually spelled.
        secrets = {**self.SECRETS, "baseline": {**self.SECRETS["baseline"], "stores": ["actions"]}}
        repos = {"repos": [{"name": "example.github.io", "status": "cataloged"}]}
        plan = secret_names.secret_plan(secrets, repos["repos"][0], None, "example.github.io")
        self.assertEqual([row["scope"] for row in plan["rows"]], ["fleet"])
        self.assertEqual(self.errors(secrets, repos), [])

    def test_a_malformed_dotted_entry_is_skipped_rather_than_raised_on(self) -> None:
        """The per-entry checks report these shapes, so the scope check must not crash on them."""
        for field in (
            {"requiredSecrets": None},
            {"requiredSecrets": [["A"]]},
            {"publish": None},
            {"publish": ["not-an-object"]},
        ):
            with self.subTest(field=field):
                repos = {"repos": [{"name": "Example.Repo", "status": "cataloged", **field}]}
                self.assertEqual(self.errors(self.SECRETS, repos), [])

    def test_an_excluded_name_with_an_underscore_owes_no_secret_file(self) -> None:
        repos = {"repos": [{"name": "Example_Repo", "status": "excluded"}]}
        self.assertEqual(self.errors(self.SECRETS, repos), [])

    def test_a_baseline_name_with_no_scope_is_an_error(self) -> None:
        scopes = {k: v for k, v in self.SECRETS["secretScopes"].items() if k != "BASE_ONE"}
        errors = self.errors({**self.SECRETS, "secretScopes": scopes})
        self.assertEqual(
            errors, ["secrets.json: BASE_ONE is required by baseline but has no secretScopes entry"]
        )

    def test_a_mechanism_name_with_no_scope_is_an_error(self) -> None:
        scopes = {k: v for k, v in self.SECRETS["secretScopes"].items() if k != "DOCKER_ONE"}
        errors = self.errors({**self.SECRETS, "secretScopes": scopes})
        self.assertEqual(len(errors), 1)
        self.assertIn("DOCKER_ONE is required by mechanism 'docker-hub'", errors[0])

    def test_a_registry_required_secret_with_no_scope_is_an_error(self) -> None:
        repos = {"repos": [{"name": "Fixture", "requiredSecrets": ["NEW_SECRET"]}]}
        errors = self.errors(self.SECRETS, repos)
        self.assertEqual(len(errors), 1)
        self.assertIn("NEW_SECRET is required by registry entry Fixture requiredSecrets", errors[0])

    def test_a_scope_outside_the_two_is_an_error(self) -> None:
        scopes = {**self.SECRETS["secretScopes"], "REPO_ONE": "environment"}
        errors = self.errors({**self.SECRETS, "secretScopes": scopes})
        self.assertEqual(len(errors), 1)
        self.assertIn("secretScopes['REPO_ONE'] must be one of fleet, repository", errors[0])

    def test_a_missing_or_malformed_scope_table_is_an_error(self) -> None:
        tables: list[Any] = [None, [], "fleet"]
        for table in tables:
            with self.subTest(table=table):
                errors = self.errors({**self.SECRETS, "secretScopes": table})
                self.assertEqual(errors, ["secrets.json: 'secretScopes' is not an object"])


class PlainImportCase(unittest.TestCase):
    """configure.sh runs spec/resolve_description.py, which imports validate, under whatever python3 it finds."""

    def test_importing_validate_loads_no_markdown_reader(self) -> None:
        """A name the interpreter already holds at startup is a boundary rather than a finding."""
        for module in ("validate", "resolve_description"):
            with self.subTest(module=module):
                before, after = import_delta(Path(validate.__file__).parent, module)
                if before:
                    self.skipTest(
                        f"this interpreter imports {', '.join(before)} at startup, so the import delta cannot be read here"
                    )
                self.assertEqual(after, [], f"importing {module} pulled in a Markdown reader")


class CodecovEntryCase(unittest.TestCase):
    """The live manifest names the Codecov configuration once, as `.codecov.yml`."""

    def test_the_live_codecov_entry_names_only_the_dotfile(self) -> None:
        baseline: list[dict[str, Any]] = validate.load("spec/files.json")["baseline"]
        paths = [item["path"] for item in baseline if "codecov" in item["path"]]

        self.assertEqual(paths, [".codecov.yml"])
        self.assertEqual([item["path"] for item in baseline if "alternatives" in item], [])


class PythonVersionUnitCase(unittest.TestCase):
    """The carried .python-version unit is a presence unit.

    Each repository's line is its own, so a fidelity that dates or hashes a copy would flag every other line.
    """

    def test_the_unit_judges_presence_alone(self) -> None:
        baseline: list[dict[str, Any]] = validate.load("spec/files.json")["baseline"]
        units = [item for item in baseline if item["path"] == ".python-version"]
        self.assertEqual(
            units,
            [
                {
                    "path": ".python-version",
                    "reference": "catalog/snippets/configs/.python-version",
                    "appliesTo": ["python"],
                }
            ],
        )


class ReferenceExistsCase(unittest.TestCase):
    """A files.json unit's reference has to be a file in this checkout, whatever the unit's fidelity."""

    def test_a_reference_that_is_no_file_is_refused_at_every_fidelity(self) -> None:
        load = validate.load
        units = {"absent.json": "presence", "absent.md": "intent", "spec": "verbatim"}
        files: dict[str, Any] = load("spec/files.json")
        files["baseline"] += [
            {"path": f"fixture-{fidelity}", "reference": ref, "fidelity": fidelity}
            for ref, fidelity in units.items()
        ]
        files["baseline"].append({"path": "fixture-default", "reference": "absent.json"})
        out = io.StringIO()
        with (
            unittest.mock.patch.object(
                validate, "load", lambda rel: files if rel == "spec/files.json" else load(rel)
            ),
            contextlib.redirect_stdout(out),
        ):
            status = validate.main([])
        self.assertEqual(status, 1)
        for path, ref in [
            *((f"fixture-{fidelity}", ref) for ref, fidelity in units.items()),
            ("fixture-default", "absent.json"),
        ]:
            with self.subTest(path=path):
                self.assertIn(
                    f"files.json: {path} reference '{ref}' is not a file in this checkout",
                    out.getvalue(),
                )


class RepoOwnedKeysCase(unittest.TestCase):
    """A files.json unit's repoOwnedKeys name leaves of a JSON intent reference, and nothing else."""

    SNIPPET = "catalog/snippets/configs/global.json"

    def test_the_live_global_json_unit_declares_its_sdk_version(self) -> None:
        baseline: list[dict[str, Any]] = validate.load("spec/files.json")["baseline"]
        unit = next(item for item in baseline if item["path"] == "global.json")
        self.assertEqual(unit["repoOwnedKeys"], ["sdk.version"])
        self.assertEqual(
            validate.repo_owned_errors(
                "global.json", "intent", self.SNIPPET, unit["repoOwnedKeys"]
            ),
            [],
        )

    def test_a_malformed_declaration_is_refused(self) -> None:
        cases = [
            ("an empty list", "intent", self.SNIPPET, [], "must be a non-empty array"),
            ("a non-string key", "intent", self.SNIPPET, [1], "must be a non-empty array"),
            ("a null declaration", "intent", self.SNIPPET, None, "must be a non-empty array"),
            (
                "a verbatim unit",
                "verbatim",
                self.SNIPPET,
                ["sdk.version"],
                "needs fidelity 'intent'",
            ),
            ("no reference", "intent", None, ["sdk.version"], "needs fidelity 'intent'"),
            ("a reference not JSON", "intent", "AGENTS.md", ["sdk.version"], "parses as JSON"),
            ("a key not a leaf", "intent", self.SNIPPET, ["sdk"], "'sdk' is not a leaf"),
            (
                "a key absent",
                "intent",
                self.SNIPPET,
                ["sdk.channel"],
                "'sdk.channel' is not a leaf",
            ),
        ]
        for label, fid, ref, owned, want in cases:
            with self.subTest(label):
                errors = validate.repo_owned_errors("global.json", fid, ref, owned)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(want, errors[0])


class VersionLiteralCase(unittest.TestCase):
    """The hub's instruction documents name no three-part version or commit SHA, verbatim sections included."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_rejects_a_bare_tag_example_inside_a_verbatim_section(self) -> None:
        heading = "Workflow YAML Conventions"
        baseline: list[dict[str, Any]] = validate.load("spec/files.json")["baseline"]
        governance = next(item for item in baseline if item["path"] == "GOVERNANCE.md")
        self.assertIn(
            {"name": heading, "fidelity": "verbatim"},
            [
                {"name": s.get("name"), "fidelity": s.get("fidelity")}
                for s in governance["sections"]
            ],
        )
        (self.root / "GOVERNANCE.md").write_text(
            f"# Governance\n\n## {heading}\n\nWrite the bare tag, such as `# 2.7.1`, as published.\n",
            encoding="utf-8",
        )

        errors = validate.version_literal_errors(self.root)

        self.assertEqual(1, len(errors))
        self.assertIn("GOVERNANCE.md", errors[0])
        self.assertIn("2.7.1", errors[0])

    def test_accepts_a_placeholder_example(self) -> None:
        (self.root / "GOVERNANCE.md").write_text(
            "# Governance\n\n## Rule\n\nWrite `# vX.Y.Z` or the bare `# X.Y.Z`, or 1.0.N.\n",
            encoding="utf-8",
        )

        self.assertEqual(validate.version_literal_errors(self.root), [])

    def test_hub_instruction_documents_name_no_version(self) -> None:
        root = Path(__file__).resolve().parents[1]

        self.assertEqual(validate.version_literal_errors(root), [])


class ModelTierCase(unittest.TestCase):
    """spec/model-tiers.json keeps its invariants, and AGENTS.md's tier table renders it exactly."""

    TABLE = (
        "| Tool | `highest` | `frontier` | `standard` | `bulk` |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| Claude Code | `fable` | `opus` | `sonnet` | `haiku` |\n"
    )

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "spec").mkdir()
        self.models: dict[str, object] = {
            "highest": "fable",
            "frontier": "opus",
            "standard": "sonnet",
            "bulk": "haiku",
        }
        self.config: dict[str, object] = {
            "tiers": ["highest", "frontier", "standard", "bulk"],
            "maintainerOnly": "highest",
            "defaultTier": "frontier",
            "tools": {"claude-code": {"name": "Claude Code", "models": self.models}},
        }

    def errors(self, table: str = TABLE) -> list[str]:
        (self.root / "spec/model-tiers.json").write_text(json.dumps(self.config), encoding="utf-8")
        (self.root / "AGENTS.md").write_text(
            f"# Agents\n\n### Model Tiers\n\n{table}\nAfter.\n", encoding="utf-8"
        )
        return validate.model_tier_errors(self.root)

    def test_accepts_a_table_that_renders_the_config(self) -> None:
        self.assertEqual(self.errors(), [])

    def test_rejects_a_table_naming_another_model(self) -> None:
        errors = self.errors(self.TABLE.replace("| `opus` |", "| `fable` |"))

        self.assertEqual(1, len(errors))
        self.assertIn("does not match", errors[0])

    def test_rejects_the_maintainer_only_tier_as_the_default(self) -> None:
        self.config["defaultTier"] = "highest"

        self.assertTrue(any("defaultTier" in e for e in self.errors()))

    def test_rejects_a_tool_missing_a_tier(self) -> None:
        del self.models["bulk"]

        self.assertTrue(any("exactly the declared tiers" in e for e in self.errors()))

    def test_rejects_a_model_that_is_not_a_non_empty_string(self) -> None:
        for value in (None, 7, ""):
            with self.subTest(value=value):
                self.models["highest"] = value

                self.assertTrue(any("non-empty model name" in e for e in self.errors()))

    def test_rejects_a_tier_sharing_the_maintainer_only_model(self) -> None:
        self.models["frontier"] = "Fable"

        self.assertTrue(any("no other tier shares" in e for e in self.errors()))

    def test_reports_a_maintainer_only_value_that_is_not_a_string(self) -> None:
        self.config["maintainerOnly"] = []

        self.assertTrue(any("maintainerOnly" in e for e in self.errors()))

    def test_rejects_a_repeated_tier_name(self) -> None:
        self.config["tiers"] = ["highest", "frontier", "standard", "bulk", "bulk"]

        self.assertTrue(any("must not repeat a name" in e for e in self.errors()))

    def test_rejects_a_tools_list_instead_of_an_object(self) -> None:
        self.config["tools"] = []

        self.assertTrue(any("tools an object" in e for e in self.errors()))

    def test_rejects_a_tier_that_is_not_a_string(self) -> None:
        self.config["tiers"] = [["highest"]]

        self.assertTrue(any("a list of strings" in e for e in self.errors()))

    def test_rejects_a_tool_entry_that_is_not_an_object(self) -> None:
        self.config["tools"] = {"claude-code": "opus"}

        self.assertTrue(any("needs a name and a models object" in e for e in self.errors()))

    def test_accepts_a_tool_without_inheriting_agent_types(self) -> None:
        self.assertNotIn("inheritingAgentTypes", self.config["tools"]["claude-code"])  # type: ignore[index]

        self.assertEqual(self.errors(), [])

    def test_accepts_a_list_of_inheriting_agent_types(self) -> None:
        self.config["tools"]["claude-code"]["inheritingAgentTypes"] = ["Explore", "Plan"]  # type: ignore[index]

        self.assertEqual(self.errors(), [])

    def test_rejects_malformed_inheriting_agent_types(self) -> None:
        for value in ("Explore", [""], [7], ["Plan", "plan"]):
            with self.subTest(value=value):
                self.config["tools"]["claude-code"]["inheritingAgentTypes"] = value  # type: ignore[index]

                self.assertTrue(any("inheritingAgentTypes" in e for e in self.errors()))

    def test_the_hub_table_matches_the_hub_config(self) -> None:
        self.assertEqual(validate.model_tier_errors(Path(__file__).resolve().parents[1]), [])


class DescriptionErrorsCase(unittest.TestCase):
    """registry/repos.json's optional `description` (GOVERNANCE.md "Repository Details")."""

    def test_a_plain_short_sentence_is_clean(self) -> None:
        self.assertEqual(validate.description_errors("Fixture", "A short tagline."), [])

    def test_whitespace_only_is_rejected(self) -> None:
        self.assertEqual(
            validate.description_errors("Fixture", "   "),
            ["Fixture: description must be a non-empty string"],
        )

    def test_an_explicit_null_is_rejected_rather_than_read_as_absent(self) -> None:
        self.assertEqual(
            validate.description_errors("Fixture", None),
            ["Fixture: description must be a non-empty string"],
        )

    def test_for_repo_an_absent_key_produces_no_errors(self) -> None:
        self.assertEqual(validate.description_errors_for_repo({}, "Fixture"), [])

    def test_for_repo_an_explicit_null_is_rejected_rather_than_read_as_absent(self) -> None:
        # Locks in the presence-vs-None guard: this regresses to `[]` if it is ever weakened back to `is not None`.
        self.assertEqual(
            validate.description_errors_for_repo({"description": None}, "Fixture"),
            ["Fixture: description must be a non-empty string"],
        )

    def test_a_non_string_is_rejected(self) -> None:
        self.assertEqual(
            validate.description_errors("Fixture", 42),
            ["Fixture: description must be a non-empty string"],
        )

    def test_an_inline_markdown_link_is_rejected(self) -> None:
        self.assertEqual(
            validate.description_errors("Fixture", "See [docs](https://example.test) for more."),
            ["Fixture: description carries Markdown links - keep it link-free plain text"],
        )

    def test_a_reference_style_markdown_link_is_rejected(self) -> None:
        self.assertEqual(
            validate.description_errors("Fixture", "See [docs][ref] for more."),
            ["Fixture: description carries Markdown links - keep it link-free plain text"],
        )

    def test_a_nested_bracket_link_label_is_rejected(self) -> None:
        # Regresses a gap where `[^\]]*` stopped at the first `]` and missed a label with its own brackets.
        self.assertEqual(
            validate.description_errors(
                "Fixture", "See [API [docs]](https://example.test) for more."
            ),
            ["Fixture: description carries Markdown links - keep it link-free plain text"],
        )

    def test_a_destination_with_two_parenthesized_groups_is_rejected(self) -> None:
        # Regresses the matching gap on the destination side: more than one balanced `()` run after the link.
        self.assertEqual(
            validate.description_errors(
                "Fixture", "See [docs](https://example.test/a_(b)_(c)) for more."
            ),
            ["Fixture: description carries Markdown links - keep it link-free plain text"],
        )

    def test_a_link_nested_inside_a_non_link_bracket_run_is_still_rejected(self) -> None:
        # A failed outer span used to jump past the whole run instead of retrying one character in.
        # That skipped the valid inner link in `[[docs](url)]`.
        self.assertEqual(
            validate.description_errors("Fixture", "See [[docs](url)] for more."),
            ["Fixture: description carries Markdown links - keep it link-free plain text"],
        )

    def test_an_escaped_bracket_inside_a_label_does_not_corrupt_the_match(self) -> None:
        # A backslash-escaped `\[` used to count as real nesting, corrupting the label match.
        # It reads as a literal character instead.
        self.assertEqual(
            validate.description_errors("Fixture", r"See [API \[docs](url) for more."),
            ["Fixture: description carries Markdown links - keep it link-free plain text"],
        )

    def test_leading_or_trailing_whitespace_is_rejected(self) -> None:
        # Not silently trimmed here, even though spec/audit.py and configure.sh both strip it defensively.
        # Rejecting it at the source keeps the registry's own text the exact canonical form every mirror carries.
        self.assertEqual(
            validate.description_errors("Fixture", "  A short tagline.  "),
            [
                "Fixture: description must be plain single-line text with no leading or trailing whitespace"
            ],
        )

    def test_an_embedded_newline_is_rejected(self) -> None:
        self.assertEqual(
            validate.description_errors("Fixture", "A tagline.\nA second line."),
            [
                "Fixture: description must be plain single-line text with no leading or trailing whitespace"
            ],
        )

    def test_a_long_run_of_unmatched_brackets_stays_linear(self) -> None:
        # A run of unmatched '[' used to re-scan the remaining text from every position.
        # That was O(N^2), and a slow run here means a regression back to it.
        start = time.monotonic()
        validate.contains_description_markdown_link("[" * 20000)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_exactly_the_cap_is_clean(self) -> None:
        self.assertEqual(validate.description_errors("Fixture", "a" * 100), [])

    def test_over_the_cap_is_rejected(self) -> None:
        self.assertEqual(
            validate.description_errors("Fixture", "a" * 101),
            ["Fixture: description is 101 characters, over the 100-char limit"],
        )


class ProfileErrorsCase(unittest.TestCase):
    """registry/repos.json's `profiles`, which Python never appears in (spec/type-model.md "Profiles: build vs lint-only")."""

    TYPE_DEFS: ClassVar[dict[str, dict[str, object]]] = {
        "python": {"checks": []},
        "widget": {"profiles": ["build", "lint-only"]},
        "gizmo": {"checks": []},
    }

    def test_a_python_profile_is_refused_with_the_per_directory_reason(self) -> None:
        for prof in ("build", "lint-only"):
            with self.subTest(prof=prof):
                errors = validate.profile_errors(
                    "Fixture", {"python": prof}, ["python"], self.TYPE_DEFS
                )
                self.assertEqual(len(errors), 1)
                self.assertIn("Fixture: profiles declares 'python'", errors[0])
                self.assertIn("pythonDirectories", errors[0])
                self.assertIn("pyproject.toml shape", errors[0])

    def test_a_python_profile_is_refused_even_beside_a_valid_one(self) -> None:
        errors = validate.profile_errors(
            "Fixture",
            {"python": "build", "widget": "lint-only"},
            ["python", "widget"],
            self.TYPE_DEFS,
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("profiles declares 'python'", errors[0])

    def test_another_type_keeps_its_profile(self) -> None:
        self.assertEqual(
            validate.profile_errors("Fixture", {"widget": "lint-only"}, ["widget"], self.TYPE_DEFS),
            [],
        )

    def test_a_type_defining_no_profiles_is_still_refused_generically(self) -> None:
        self.assertEqual(
            validate.profile_errors("Fixture", {"gizmo": "build"}, ["gizmo"], self.TYPE_DEFS),
            ["Fixture: type 'gizmo' profile 'build' not in its allowed profiles []"],
        )

    def test_a_profile_for_an_undeclared_type_is_refused(self) -> None:
        self.assertEqual(
            validate.profile_errors("Fixture", {"widget": "build"}, ["gizmo"], self.TYPE_DEFS),
            ["Fixture: profile declared for 'widget', not one of the repo's types"],
        )

    def test_a_profiles_value_that_is_not_an_object_is_refused(self) -> None:
        self.assertEqual(
            validate.profile_errors("Fixture", ["python"], ["python"], self.TYPE_DEFS),
            ["Fixture: profiles must be an object mapping a type to its profile"],
        )

    def test_the_shipped_registry_draws_no_profile_error(self) -> None:
        type_defs: dict[str, Any] = validate.load("spec/project-types.json")["types"]
        self.assertNotIn("profiles", type_defs["python"])
        repos: list[dict[str, Any]] = validate.load("registry/repos.json")["repos"]
        for repo in repos:
            with self.subTest(repo=repo["name"]):
                self.assertNotIn("python", repo.get("profiles", {}))
                self.assertEqual(
                    validate.profile_errors(
                        repo["name"], repo.get("profiles", {}), repo.get("types", []), type_defs
                    ),
                    [],
                )


class TreeSourceRootCase(unittest.TestCase):
    """A tree source naming the repository root is refused however it is spelled."""

    def test_rejects_every_spelling_that_reduces_to_the_root(self) -> None:
        for value in (".", "./", ".//.", ".///.", "./."):
            with self.subTest(value=value):
                self.assertTrue(validate.reduces_to_repo_root(value))

    def test_accepts_a_source_below_the_root(self) -> None:
        for value in (
            ".github/skills",
            "spec",
            "a/b/c",
            ".github",
            "./docs",
            "docs//sub",
            "docs/./sub",
        ):
            with self.subTest(value=value):
                self.assertFalse(validate.reduces_to_repo_root(value))


HOST_GATE_SCRIPTS = ("host_gate.py", "run_deadline.py")


def copy_host_gate(root: Path, extra: tuple[str, ...] = ()) -> None:
    """Put the scripts the gate reads a host tool through into a scratch tree, with any `extra` it imports."""
    (root / "scripts").mkdir(exist_ok=True)
    for module in HOST_GATE_SCRIPTS + extra:
        shutil.copy(validate.ROOT / "scripts" / module, root / "scripts" / module)


def run_gate_on_files(
    overrides: dict[str, object], make_tree: Callable[[Path], object] | None = None
) -> str:
    """Run the real spec gate against a scratch tree whose files.json carries `overrides`, returning its output.

    The scratch tree holds spec/, registry/, an empty real/sub directory for a declared source to name, and the shipped repo-owned tests directory.
    It also holds the scripts the gate imports to render a registry entry's agentPolicy, since the copied registry can carry one.
    """
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        shutil.copytree(validate.ROOT / "spec", root / "spec")
        shutil.copytree(validate.ROOT / "registry", root / "registry")
        copy_host_gate(root, ("agent_policy.py", "pr_review_policy.py", "gh_graphql.py"))
        (root / "real" / "sub").mkdir(parents=True)
        (root / "tests").mkdir()
        if make_tree is not None:
            make_tree(root)
        files_path = root / "spec" / "files.json"
        files: dict[str, Any] = json.loads(files_path.read_text(encoding="utf-8"))
        files.update(overrides)
        files_path.write_text(json.dumps(files), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(root / "spec" / "validate.py")],
            env={**without_git_location(), "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        return result.stdout + result.stderr


class TreePathGateCase(unittest.TestCase):
    """A tree path `scripts/carry.py` refuses is refused here too, run as the real script against a scratch tree.

    Calling `escapes_repo_root` directly proves the rule and leaves the tree loop's call to it unproven.
    Every run adds a marker tree carrying one deliberate defect the loop always reports, which is how each case proves the loop ran.
    """

    def run_against(
        self, trees: list[dict[str, Any]], make_tree: Callable[[Path], object] | None = None
    ) -> str:
        marker = self.tree("real", "marker-target", fidelity="verbatim")
        output = run_gate_on_files({"trees": trees + [marker]}, make_tree)
        self.assertIn(
            "files.json: tree real fidelity must be 'verbatim-tree'",
            output,
            "the tree loop was never reached, so an absence assertion would be vacuous",
        )
        return output

    @staticmethod
    def tree(source: str, target: str, fidelity: str = "verbatim-tree") -> dict[str, Any]:
        return {
            "source": source,
            "target": target,
            "fidelity": fidelity,
            "appliesTo": "*",
            "include": ["**/*"],
            "prune": True,
        }

    @staticmethod
    def link_alias(root: Path) -> None:
        try:
            (root / "alias").symlink_to(root / "real", target_is_directory=True)
        except OSError as exc:
            raise unittest.SkipTest(f"this host cannot create a symlink: {exc}") from exc

    def test_a_backslash_spelling_is_refused(self) -> None:
        for field, value in (("source", "..\\"), ("source", "real\\sub"), ("target", "docs\\x")):
            with self.subTest(field=field, value=value):
                tree = self.tree("real", "t") | {field: value}
                self.assertIn(
                    f"tree {tree['source']} {field} '{value}' must be a path below the repository root",
                    self.run_against([tree]),
                )

    def test_a_drive_letter_spelling_is_refused(self) -> None:
        for field, value in (
            ("source", "C:real"),
            ("target", "c:/docs"),
            ("source", "real/C:x"),
            ("target", "docs/c:x"),
            ("source", "real/1:x"),
        ):
            with self.subTest(field=field, value=value):
                tree = self.tree("real", "t") | {field: value}
                self.assertIn(
                    f"tree {tree['source']} {field} '{value}' must be a path below the repository root",
                    self.run_against([tree]),
                )

    def test_a_symlinked_source_component_is_refused(self) -> None:
        for source in ("alias", "alias/sub"):
            with self.subTest(source=source):
                self.assertIn(
                    f"tree {source} source '{source}' has a symlinked component alias, which scripts/carry.py refuses",
                    self.run_against([self.tree(source, "t")], self.link_alias),
                )

    def test_a_plain_tree_draws_no_path_error(self) -> None:
        output = self.run_against([self.tree("real/sub", "t")])
        self.assertNotIn("tree real/sub source", output)
        self.assertNotIn("tree real/sub target", output)

    def test_every_tree_the_live_manifest_declares_passes_the_path_checks(self) -> None:
        trees: list[dict[str, Any]] = json.loads(
            (validate.ROOT / "spec" / "files.json").read_text(encoding="utf-8")
        )["trees"]
        self.assertTrue(trees)
        for tree in trees:
            for value in (tree["source"], tree["target"]):
                with self.subTest(value=value):
                    self.assertFalse(validate.escapes_repo_root(value))
                    self.assertIsNone(validate.symlinked_component(validate.ROOT, value))


class RepoOwnedTreeGateCase(unittest.TestCase):
    """A repo-owned tree declaration the audit cannot use is refused, run as the real script against a scratch tree.

    Every run adds a marker entry with no reason, which the loop always reports, so each absence assertion proves the loop ran.
    """

    def run_against(
        self,
        owned: list[object],
        make_tree: Callable[[Path], object] | None = None,
        overrides: dict[str, object] | None = None,
    ) -> str:
        output = run_gate_on_files(
            {**(overrides or {}), "repoOwnedTrees": [*owned, {"source": "real"}]}, make_tree
        )
        self.assertIn(
            "files.json: repo-owned tree real reason must be a non-empty string",
            output,
            "the repo-owned tree loop was never reached, so an absence assertion would be vacuous",
        )
        return output

    def test_a_misspelled_source_is_refused(self) -> None:
        output = self.run_against([{"source": "rael", "reason": "r"}])
        self.assertIn("files.json: repo-owned tree rael is missing or not a directory", output)

    def test_a_root_escaping_or_unnormalized_source_is_refused(self) -> None:
        for source in (".", "..", "../real", "./real", "real/.", "real//", "real/"):
            with self.subTest(source=source):
                self.assertIn(
                    f"files.json: repo-owned tree {source} source must be a normalized path below the repository root",
                    self.run_against([{"source": source, "reason": "r"}]),
                )

    def test_a_symlinked_source_component_is_refused(self) -> None:
        for source in ("alias", "alias/sub"):
            with self.subTest(source=source):
                self.assertIn(
                    f"files.json: repo-owned tree {source} has a symlinked component alias, below which git tracks no file",
                    self.run_against(
                        [{"source": source, "reason": "r"}], TreePathGateCase.link_alias
                    ),
                )

    def test_an_entry_without_a_source_is_refused(self) -> None:
        output = self.run_against([{"path": "real", "reason": "r"}])
        self.assertIn("files.json: repo-owned tree has an invalid source:", output)

    def test_a_plain_entry_draws_no_error(self) -> None:
        output = self.run_against([{"source": "real/sub", "reason": "r"}])
        self.assertNotIn("repo-owned tree real/sub", output)

    CARRIED: ClassVar[dict[str, object]] = {
        "trees": [
            {
                "source": "carried/kit",
                "target": "carried/kit",
                "fidelity": "verbatim-tree",
                "appliesTo": "*",
                "include": ["**/*"],
                "prune": True,
            }
        ],
        "baseline": [
            {"path": "shared/doc.md", "fidelity": "verbatim", "whole": True, "appliesTo": "*"}
        ],
    }

    @staticmethod
    def make_carried(root: Path) -> None:
        (root / "carried" / "kit" / "inner").mkdir(parents=True)
        (root / "shared").mkdir()
        (root / "shared" / "doc.md").write_text("doc\n", encoding="utf-8")

    def run_carried(self, source: str) -> str:
        return self.run_against(
            [{"source": source, "reason": "r"}], self.make_carried, self.CARRIED
        )

    def test_a_source_overlapping_a_tree_source_is_refused(self) -> None:
        for source in ("carried/kit", "carried", "carried/kit/inner"):
            with self.subTest(source=source):
                self.assertIn(
                    f"files.json: repo-owned tree {source} and tree source carried/kit have overlapping ownership",
                    self.run_carried(source),
                )

    def test_a_source_holding_a_baseline_path_is_refused(self) -> None:
        for source in ("shared", "shared/doc.md"):
            with self.subTest(source=source):
                self.assertIn(
                    f"files.json: repo-owned tree {source} and baseline path shared/doc.md have overlapping ownership",
                    self.run_carried(source),
                )

    def test_a_source_beside_carried_content_draws_no_error(self) -> None:
        output = self.run_carried("real/sub")
        self.assertNotIn("repo-owned tree real/sub", output)
        self.assertNotIn("overlapping ownership", output)

    def test_the_shipped_declaration_draws_no_error(self) -> None:
        shipped: dict[str, Any] = json.loads(
            (validate.ROOT / "spec" / "files.json").read_text(encoding="utf-8")
        )
        output = self.run_against(shipped["repoOwnedTrees"])
        for owned in shipped["repoOwnedTrees"]:
            with self.subTest(source=owned["source"]):
                self.assertNotIn(f"repo-owned tree {owned['source']} ", output)


class HostToolsGateCase(unittest.TestCase):
    """Each refusal the gate makes of spec/host-tools.json, run as the real script against a scratch tree.

    The block lives inside `main()`, so each case writes its declaration over the scratch tree's copy.
    Each malformed entry is an accepted entry with one defect over it, so each draws its own refusal and nothing else.
    The accepted entries sit in the same run as the refusals, which is what keeps their absence assertion from being vacuous.
    """

    PLATFORMS: ClassVar[dict[str, str]] = {"linux": "apt", "macos": "brew", "windows": "winget"}

    def entry(self, name: str, drop: tuple[str, ...] = (), **fields: object) -> dict[str, object]:
        """An entry the gate accepts, with `fields` over it and each key in `drop` removed."""
        entry: dict[str, object] = {
            "name": name,
            "required": True,
            "probes": [["tool", "--version"]],
            "pattern": r"(\d+(?:\.\d+)*)",
            "minimum": "1.0",
            "why": "The floor is the first release carrying the flag the build passes.",
            "source": dict(self.PLATFORMS),
            "remedy": dict(self.PLATFORMS),
            **fields,
        }
        for key in drop:
            del entry[key]
        return entry

    @staticmethod
    def refusals(declaration: object) -> list[str]:
        """The host-tools.json lines the gate prints for `declaration`, without their list marker."""

        def write(root: Path) -> None:
            (root / "spec" / "host-tools.json").write_text(
                json.dumps(declaration), encoding="utf-8"
            )

        output = run_gate_on_files({}, write)
        return [
            line.strip().removeprefix("- ")
            for line in output.splitlines()
            if line.strip().startswith("- host-tools.json: ")
        ]

    def test_each_malformed_entry_draws_its_own_refusal_alone(self) -> None:
        source = dict(self.PLATFORMS)
        cases: list[tuple[dict[str, object], str | None]] = [
            (self.entry("accepted"), None),
            (self.entry("null-floor-without-source", ("source", "remedy"), minimum=None), None),
            (self.entry("no-why", why=""), "needs a non-empty why"),
            (self.entry("string-required", required="false"), "required must be true or false"),
            (self.entry("no-pattern", ("pattern",)), "needs a non-empty pattern"),
            (self.entry("uncompilable-pattern", pattern=r"(\d+"), "pattern does not compile ("),
            (
                self.entry("captureless-pattern", pattern=r"\d+(?:\.\d+)*"),
                "pattern has no capturing group to read the version from",
            ),
            (
                self.entry("empty-probe-argument", probes=[["tool", ""]]),
                "needs 'probes' as a non-empty array of non-empty string arrays",
            ),
            (self.entry("no-minimum", ("minimum",)), "must declare 'minimum'"),
            (
                self.entry("unparsable-minimum", minimum="1.x"),
                "minimum '1.x' must be dot-separated integers or null",
            ),
            (self.entry("floor-without-source", ("source",)), "declares a floor and no 'source'"),
            (
                self.entry("misspelled-source-platform", source={**source, "macOS": "brew"}),
                "source names macOS, which no platform reads",
            ),
            (
                self.entry("empty-source-value", source={**source, "windows": ""}),
                "source.windows must be a non-empty string",
            ),
            (self.entry("floor-without-remedy", ("remedy",)), "declares a floor and no 'remedy'"),
            (
                self.entry("misspelled-remedy-platform", remedy={**source, "win": "winget"}),
                "remedy names win, which no platform reads",
            ),
            (
                self.entry("empty-remedy-value", remedy={**source, "linux": ""}),
                "remedy.linux must be a non-empty string",
            ),
            (self.entry("dup"), None),
            (self.entry("DUP"), "duplicate tool name 'DUP'"),
        ]
        cases.sort(key=lambda case: str(case[0]["name"]).lower())
        refusals = self.refusals({"tools": ["stray", {"name": ""}] + [e for e, _ in cases]})
        self.assertIn("host-tools.json: entry 'stray' needs a non-empty name", refusals)
        self.assertIn("host-tools.json: entry {'name': ''} needs a non-empty name", refusals)
        for entry, expected in cases:
            with self.subTest(name=entry["name"]):
                named = [r for r in refusals if f"'{entry['name']}'" in r]
                self.assertEqual(len(named), 0 if expected is None else 1, named)
                if expected is not None:
                    self.assertIn(expected, named[0])
        self.assertEqual(len(refusals), 2 + sum(expected is not None for _, expected in cases))

    def test_a_declaration_that_is_not_an_object_is_refused(self) -> None:
        self.assertEqual(
            self.refusals([self.entry("accepted")]),
            ["host-tools.json: top level is not an object"],
        )

    def test_a_missing_or_empty_tools_array_is_refused(self) -> None:
        declarations: list[dict[str, object]] = [
            {},
            {"tools": []},
            {"tools": {"accepted": self.entry("accepted")}},
        ]
        for declaration in declarations:
            with self.subTest(declaration=declaration):
                self.assertEqual(
                    self.refusals(declaration),
                    ["host-tools.json: 'tools' must be a non-empty array"],
                )

    def test_the_tools_are_sorted_by_their_folded_name(self) -> None:
        unsorted = (
            "host-tools.json: 'tools' is not sorted by name, which is how a reader finds an entry"
        )
        for names, expected in (
            (("b", "a"), [unsorted]),
            (("B", "a"), [unsorted]),
            (("a", "B"), []),
        ):
            with self.subTest(names=names):
                self.assertEqual(
                    self.refusals({"tools": [self.entry(name) for name in names]}), expected
                )


class RegistryNameUniquenessCase(unittest.TestCase):
    """A registry name is the key both configure.sh and audit.py resolve an entry by.

    The check lives inside `main()`. So this runs the real script against a scratch tree rather
    than calling a function that does not exist to be called. The registry is a self-contained
    fixture rather than the live one plus an entry. An unrelated registry edit therefore cannot
    move the result, and the two cases differ only in the thing under test.
    """

    def run_against(self, names: list[str]) -> str:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shutil.copytree(validate.ROOT / "spec", root / "spec")
            copy_host_gate(root)
            (root / "registry").mkdir()
            # The gate reads the schema's own property names to check for an unknown key, so the scratch tree carries it.
            shutil.copy(
                validate.ROOT / "registry" / "repos.schema.json",
                root / "registry" / "repos.schema.json",
            )
            # The marker entry carries one deliberate defect the loop always reports, which is how each case proves the loop ran.
            # Keying that proof on the names under test would leave the absence assertion below passing on a run that never reached them.
            marker = {"name": "LoopMarker", "url": "not-a-url", "status": "backlog"}
            fixture = {
                "defaults": {"groundTruthBranch": "main"},
                "repos": [
                    {
                        "name": n,
                        "url": f"https://github.com/owner{i}/repo{i}",
                        "status": "backlog",
                        "classificationPending": True,
                    }
                    for i, n in enumerate(names)
                ]
                + [marker],
            }
            (root / "registry" / "repos.json").write_text(json.dumps(fixture), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(root / "spec" / "validate.py")],
                env={**without_git_location(), "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertIn(
                "LoopMarker: url is not a github.com/<owner>/<repo> URL",
                output,
                "the registry loop was never reached, so an absence assertion would be vacuous",
            )
            return output

    def test_a_name_differing_only_by_case_is_rejected(self) -> None:
        """audit.py narrows on the same casefold, so both entries would answer one --repo."""
        self.assertIn(
            "blog: duplicate registry entry for name 'blog', already declared as 'Blog'",
            self.run_against(["Blog", "blog"]),
        )

    def test_two_names_colliding_only_under_casefold_are_rejected(self) -> None:
        """Lowercasing keeps these two distinct, so this case is what pins the dedup's normalizer."""
        sharp_s, doubled = "Stra\u00dfe", "Strasse"
        self.assertNotEqual(sharp_s.lower(), doubled.lower())
        self.assertEqual(sharp_s.casefold(), doubled.casefold())
        self.assertIn(
            "duplicate registry entry for name 'Strasse', already declared as 'Stra\u00dfe'",
            self.run_against([sharp_s, doubled]),
        )

    def test_the_collision_is_found_whichever_order_the_pair_is_declared(self) -> None:
        """Declared the other way round, the lookup rather than the insert is what has to casefold."""
        self.assertIn(
            "duplicate registry entry for name 'Stra\u00dfe', already declared as 'Strasse'",
            self.run_against(["Strasse", "Stra\u00dfe"]),
        )

    def test_a_byte_identical_name_names_the_entry_already_declared(self) -> None:
        """The commonest shape, and the one a case-differing qualifier would misdescribe."""
        self.assertIn(
            "Blog: duplicate registry entry for name 'Blog', already declared as 'Blog'",
            self.run_against(["Blog", "Blog"]),
        )

    def test_two_distinct_names_are_accepted(self) -> None:
        self.assertNotIn("duplicate registry entry for name", self.run_against(["Blog", "Utils"]))


class RegistryNameNormalizerCase(unittest.TestCase):
    """The narrowing in spec/audit.py, which must normalize a name the way spec/validate.py dedupes it.

    This reads only spec/audit.py. The dedup's own normalizer is pinned by
    `RegistryNameUniquenessCase` above, whose casefold-only collision fails under lowercasing.

    The narrowing lives inside `main()`, so the three lines that do it are lifted out of the file
    and executed here. Restating them would leave a test that agrees with itself while the two
    files disagree, which is the defect this pins.
    """

    def narrow(self, declared: list[str], typed: list[str]) -> tuple[list[str], set[str]]:
        source = (validate.ROOT / "spec" / "audit.py").read_text(encoding="utf-8")
        lines: list[tuple[str, str, str]] = re.findall(
            r"^(    wanted = \{.*?\n)|^(        repos = \[r for r in repos.*?\n)|^(        missing = wanted -.*?\n)",
            source,
            re.MULTILINE,
        )
        # The three sit at two indent levels in their own function, so each is dedented on its own.
        found = [part.strip() for group in lines for part in group if part]
        self.assertEqual(len(found), 3, f"expected three narrowing lines, got: {found}")
        block = "\n".join(found)
        # One dict as both globals and locals.
        # This is because with two, a comprehension's free variable resolves against the empty globals and raises below 3.12 rather than reading the local.
        scope: dict[str, Any] = {
            "a": type("Args", (), {"names": typed})(),
            "repos": [{"name": n} for n in declared],
        }
        exec(block, scope)  # noqa: S102
        selected, missing = scope["repos"], scope["missing"]
        # 7. The lifted lines are source rather than typed code, so their shapes are asserted.
        self.assertIsInstance(selected, list)
        self.assertIsInstance(missing, set)
        return [r["name"] for r in selected], missing

    def test_a_name_whose_casefold_differs_from_its_lowercase_is_selectable(self) -> None:
        """`Stra` + sharp s lowercases to itself and casefolds to `strasse`, so the two disagree."""
        sharp_s = "Stra\u00dfe"
        self.assertNotEqual(sharp_s.lower(), sharp_s.casefold())
        # The typed name carries the character too, so the line normalizing `a.names` is pinned alongside the two normalizing the entries.
        # An ASCII spelling would leave that first line free.
        typed = "STRA\u00dfE"
        self.assertNotEqual(typed.lower(), typed.casefold())
        selected, missing = self.narrow([sharp_s], [typed])
        self.assertEqual(selected, [sharp_s])
        self.assertEqual(missing, set())

    def test_an_absent_name_is_reported_missing(self) -> None:
        selected, missing = self.narrow(["Blog"], ["Utils"])
        self.assertEqual(selected, [])
        self.assertEqual(missing, {"utils"})


class RegistryEnvironmentCase(unittest.TestCase):
    """A registry `environments` entry is shape-checked here, since CI runs no JSON-schema validation."""

    def errors(self, envs: object) -> list[str]:
        return validate.environment_errors_for_repo({"environments": envs}, "Fixture")

    def test_a_repo_declaring_no_environments_is_clean(self) -> None:
        self.assertEqual(validate.environment_errors_for_repo({}, "Fixture"), [])

    def test_each_valid_branch_policy_form_is_clean(self) -> None:
        for env in (
            {"name": "pypi", "branchPolicy": "custom", "branches": ["develop", "main"]},
            {"name": "production", "branchPolicy": "none"},
        ):
            with self.subTest(policy=env["branchPolicy"]):
                self.assertEqual(self.errors([env]), [])

    def test_a_custom_policy_declaring_no_branches_is_rejected(self) -> None:
        self.assertEqual(
            self.errors([{"name": "pypi", "branchPolicy": "custom"}]),
            ["Fixture: environments[0] branchPolicy custom must declare 'branches'"],
        )

    def test_a_custom_policy_declaring_an_empty_branch_set_is_accepted(self) -> None:
        """Presence is the test, so an empty list declares that the environment allows nothing."""
        self.assertEqual(
            self.errors([{"name": "pypi", "branchPolicy": "custom", "branches": []}]), []
        )

    def test_a_policy_naming_no_branch_set_may_not_declare_one(self) -> None:
        self.assertEqual(
            self.errors([{"name": "e", "branchPolicy": "none", "branches": ["main"]}]),
            [
                (
                    "Fixture: environments[0] branchPolicy none names no branch set, "
                    "so it must not declare 'branches'"
                )
            ],
        )

    def test_githubs_protected_branches_form_is_not_declarable(self) -> None:
        """It counts classic branch protection, which the fleet removes, so declaring it would assert a gate that does not exist."""
        self.assertEqual(
            self.errors([{"name": "e", "branchPolicy": "protected"}]),
            [("Fixture: environments[0] branchPolicy 'protected' invalid (expected custom, none)")],
        )

    def test_an_unknown_branch_policy_is_rejected(self) -> None:
        self.assertEqual(
            self.errors([{"name": "e", "branchPolicy": "everything"}]),
            [
                (
                    "Fixture: environments[0] branchPolicy 'everything' invalid "
                    "(expected custom, none)"
                )
            ],
        )

    def test_a_missing_branch_policy_is_reported_as_absent(self) -> None:
        """Absence goes through its own branch: the repr of a missing field differs from the valid "none" by case alone."""
        self.assertEqual(
            self.errors([{"name": "e"}]),
            ["Fixture: environments[0] missing 'branchPolicy' (expected custom, none)"],
        )

    def test_an_explicit_null_is_declared_but_invalid_not_absent(self) -> None:
        """Presence is the test, matching description_errors_for_repo, so a null cannot pass as a repo declaring none."""
        self.assertEqual(
            validate.environment_errors_for_repo({"environments": None}, "Fixture"),
            ["Fixture: environments must be a list"],
        )

    SHAPE = "Fixture: environments[0] name {!r} is not one line of printable ASCII with no leading or trailing space"

    def test_a_missing_or_empty_name_is_rejected(self) -> None:
        for env in ({"branchPolicy": "none"}, {"name": "", "branchPolicy": "none"}):
            with self.subTest(env=env):
                self.assertEqual(
                    self.errors([env]),
                    ["Fixture: environments[0] missing or empty 'name'"],
                )

    def test_a_blank_name_is_reported_by_the_grammar_rather_than_as_empty(self) -> None:
        """It is a non-empty string of the wrong shape, and calling it empty needs the notion of whitespace the grammar drops."""
        self.assertEqual(
            self.errors([{"name": "  ", "branchPolicy": "none"}]),
            [self.SHAPE.format("  ")],
        )

    def test_a_name_with_surrounding_whitespace_is_rejected(self) -> None:
        """Padding survives an emptiness check, since a padded name is a non-empty string."""
        for name in ("pypi ", " pypi", "\tpypi"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.errors([{"name": name, "branchPolicy": "none"}]),
                    [self.SHAPE.format(name)],
                )

    def test_a_name_padded_with_something_str_strip_does_not_remove_is_rejected(self) -> None:
        """The defect a whitespace test cannot reach: each of these is invisible and is left standing by str.strip().
        Each is exactly as unmatchable by configure.sh's `select(.name == $n)` as a trailing space.
        """
        for pad in ("\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad", "\u180e"):
            name = f"pypi{pad}"
            with self.subTest(pad=pad):
                self.assertEqual(name, name.strip())
                self.assertEqual(
                    self.errors([{"name": name, "branchPolicy": "none"}]),
                    [self.SHAPE.format(name)],
                )

    def test_a_name_carrying_an_interior_space_is_accepted(self) -> None:
        """GitHub documents no character restriction on the name beyond length and uniqueness, and nothing downstream splits on one."""
        self.assertEqual(self.errors([{"name": "prod env", "branchPolicy": "none"}]), [])

    def test_a_padded_name_beside_its_trimmed_twin_is_reported_for_its_padding(self) -> None:
        """The two are different strings, so they never collided as duplicates, before this check or after it."""
        self.assertEqual(
            self.errors(
                [
                    {"name": "pypi", "branchPolicy": "none"},
                    {"name": "pypi ", "branchPolicy": "none"},
                ]
            ),
            [self.SHAPE.format("pypi ").replace("environments[0]", "environments[1]")],
        )

    def test_identical_padded_names_report_the_padding_and_defer_the_duplicate(self) -> None:
        """A padded name never reaches the seen set, so the duplicate it also is surfaces on the run after the padding is fixed.

        Reporting the padding alone is the deliberate half. The duplicate is a consequence of it
        rather than a second defect, and naming both would report a symptom beside its cause.
        """
        self.assertEqual(
            self.errors(
                [
                    {"name": "pypi ", "branchPolicy": "none"},
                    {"name": "pypi ", "branchPolicy": "none"},
                ]
            ),
            [
                self.SHAPE.format("pypi "),
                self.SHAPE.format("pypi ").replace("environments[0]", "environments[1]"),
            ],
        )

    def test_two_entries_for_one_environment_are_rejected(self) -> None:
        self.assertEqual(
            self.errors(
                [{"name": "pypi", "branchPolicy": "none"}, {"name": "pypi", "branchPolicy": "none"}]
            ),
            ["Fixture: environments[1] duplicate environment 'pypi'"],
        )

    def test_declared_store_names_are_clean(self) -> None:
        env = {
            "name": "staging",
            "branchPolicy": "none",
            "secrets": ["DEPLOY_KEY"],
            "variables": [],
        }
        self.assertEqual(self.errors([env]), [])

    def test_a_store_name_list_must_be_an_array(self) -> None:
        env = {"name": "staging", "branchPolicy": "none", "variables": "SITE_URL"}
        self.assertEqual(
            self.errors([env]),
            ["Fixture: environments[0] variables must be an array of variable names"],
        )

    def test_a_store_name_of_the_wrong_shape_is_rejected(self) -> None:
        """Each would be compared exactly against an upper-case stored name, so it reports missing forever."""
        for bad in ("site_url", "SITE_URL ", "GITHUB_TOKEN", "1KEY", 7):
            with self.subTest(name=bad):
                env = {"name": "staging", "branchPolicy": "none", "secrets": [bad]}
                self.assertEqual(
                    self.errors([env]),
                    [
                        (
                            f"Fixture: environments[0] secrets entry {bad!r} is not a GitHub secret name "
                            f"({validate.SECRET_NAME_SHAPE})"
                        )
                    ],
                )

    def test_a_forbidden_name_an_environment_declares_is_found(self) -> None:
        """The audit would report it missing until stored and forbidden once stored, so it can never pass."""
        repo = {
            "environments": [
                {"name": "pypi", "branchPolicy": "none", "secrets": ["OLD_TOKEN", "KEPT"]},
                {"name": "docs", "branchPolicy": "none", "variables": ["OLD_TOKEN", "LEGACY"]},
                "malformed",
            ]
        }
        self.assertEqual(
            validate.forbidden_environment_names(repo, ["OLD_TOKEN", "LEGACY", "ABSENT"]),
            ["LEGACY", "OLD_TOKEN"],
        )
        self.assertEqual(validate.forbidden_environment_names({}, ["OLD_TOKEN"]), [])

    def test_one_name_in_both_lists_is_accepted(self) -> None:
        """A secret and a variable are separate stores, so one name may sit in each."""
        env = {
            "name": "staging",
            "branchPolicy": "none",
            "secrets": ["SITE"],
            "variables": ["SITE"],
        }
        self.assertEqual(self.errors([env]), [])

    def test_a_non_list_and_a_non_object_entry_are_rejected(self) -> None:
        self.assertEqual(self.errors({"name": "e"}), ["Fixture: environments must be a list"])
        self.assertEqual(self.errors(["pypi"]), ["Fixture: environments[0] must be an object"])

    def test_branches_must_be_non_empty_strings(self) -> None:
        for branches in (["main", ""], [1], "main"):
            with self.subTest(branches=branches):
                self.assertEqual(
                    self.errors([{"name": "e", "branchPolicy": "custom", "branches": branches}]),
                    ["Fixture: environments[0] branches must be a list of non-empty strings"],
                )

    def test_branches_off_the_grammar_are_rejected(self) -> None:
        """Every offending entry is named, since reporting only the first would hide the rest behind one fix round."""
        self.assertEqual(
            self.errors(
                [
                    {
                        "name": "e",
                        "branchPolicy": "custom",
                        "branches": [" main", "dev", "next\t", "  ", "rel\u200b"],
                    }
                ]
            ),
            [
                "Fixture: environments[0] branches [' main', 'next\\t', '  ', 'rel\\u200b']"
                + " are not printable ASCII with no spaces"
            ],
        )

    def test_a_ref_pattern_carrying_a_slash_and_a_star_is_accepted(self) -> None:
        """A deployment branch policy name is a pattern. A grammar fitted to the three plain names the registry
        declares today would therefore pass every test here. It would refuse the first adopter declaring a release line.
        """
        self.assertEqual(
            self.errors(
                [
                    {
                        "name": "e",
                        "branchPolicy": "custom",
                        "branches": ["releases/*", "v1.*", "feature/JIRA-123"],
                    }
                ]
            ),
            [],
        )

    def test_a_branch_declared_twice_is_rejected(self) -> None:
        """configure.sh sorts and joins both sides, so the duplicate makes the declaration longer than any live set."""
        self.assertEqual(
            self.errors(
                [{"name": "e", "branchPolicy": "custom", "branches": ["main", "main", "dev"]}]
            ),
            ["Fixture: environments[0] branches ['main'] are declared more than once"],
        )

    def test_an_empty_branch_is_reported_as_empty_rather_than_off_the_grammar(self) -> None:
        """The empty string carries no shape to report, so the non-empty check owns it and reports it once."""
        self.assertEqual(
            self.errors([{"name": "e", "branchPolicy": "custom", "branches": ["main", ""]}]),
            ["Fixture: environments[0] branches must be a list of non-empty strings"],
        )

    def test_the_live_registry_declares_only_shapes_this_check_accepts(self) -> None:
        """The fixtures above prove the rule, and this proves the registry the rule is applied to."""
        registry: dict[str, Any] = json.loads(
            (validate.ROOT / "registry" / "repos.json").read_text(encoding="utf-8")
        )
        for repo in registry["repos"]:
            with self.subTest(repo=repo.get("name")):
                self.assertEqual(validate.environment_errors_for_repo(repo, repo["name"]), [])


def gate_on_an_ansi_console(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the gate in `root` with its child's streams in cp1252, as a Windows console gives them.

    `PYTHONUTF8` is dropped too, as a host with UTF-8 Mode off runs the child.
    """
    env = {k: v for k, v in without_git_location().items() if k != "PYTHONUTF8"}
    return subprocess.run(
        [sys.executable, str(root / "spec" / "validate.py")],
        env={**env, "PYTHONIOENCODING": "cp1252"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


class RegistryEntryGateCase(unittest.TestCase):
    """The checks that live inside `main()`, run as the real script against a scratch tree.

    Calling the helper functions directly proves the grammar and leaves the wiring unproven. Deleting the
    `errors.extend(...)` line, or putting a `.strip()` back before the url match, leaves every direct-call test green.
    The registry is a self-contained fixture rather than the live one plus an entry, so an unrelated registry edit
    cannot move the result.
    """

    def run_against(
        self,
        entry: dict[str, Any],
        defaults: dict[str, Any] | None = None,
        ansi_console: bool = False,
    ) -> str:
        """The gate's output for one entry, its child's streams in UTF-8 unless `ansi_console` asks for cp1252."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shutil.copytree(validate.ROOT / "spec", root / "spec")
            copy_host_gate(root)
            (root / "registry").mkdir()
            # The gate reads the schema's own property names to check for an unknown key, so the scratch tree carries it.
            shutil.copy(
                validate.ROOT / "registry" / "repos.schema.json",
                root / "registry" / "repos.schema.json",
            )
            # One deliberate defect the loop always reports, which is how each case proves the loop ran at all.
            marker = {"name": "LoopMarker", "url": "not-a-url", "status": "backlog"}
            fixture = {"defaults": defaults or {}, "repos": [entry, marker]}
            (root / "registry" / "repos.json").write_text(json.dumps(fixture), encoding="utf-8")
            if ansi_console:
                result = gate_on_an_ansi_console(root)
            else:
                result = subprocess.run(
                    [sys.executable, str(root / "spec" / "validate.py")],
                    env={**without_git_location(), "PYTHONIOENCODING": "utf-8"},
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                    check=False,
                )
            output = result.stdout + result.stderr
            self.assertIn(
                "LoopMarker: url is not a github.com/<owner>/<repo> URL",
                output,
                "the registry loop was never reached, so an absence assertion would be vacuous",
            )
            return output

    def entry(self, **overrides: object) -> dict[str, Any]:
        base = {
            "name": "Fixture",
            "url": "https://github.com/owner/Fixture",
            "status": "backlog",
            "classificationPending": True,
        }
        base.update(overrides)
        # An override of None drops the key, which is how a case declares a field absent rather than declared null.
        return {k: v for k, v in base.items() if v is not None}

    def test_a_cataloged_repo_declares_one_publishing_model(self) -> None:
        """Each model token is accepted, and the retired two-phase and none tokens and an absent one are refused."""
        expected = "expected one of dispatch-only, scheduled, scheduled-upstream-pin, bot-push"
        for trigger in ("dispatch-only", "scheduled", "scheduled-upstream-pin", "bot-push"):
            with self.subTest(trigger=trigger):
                output = self.run_against(self.cataloged(releaseTrigger=trigger))
                self.assertNotIn("releaseTrigger", output)
        for refused in ("two-phase", "none", None):
            with self.subTest(refused=refused):
                output = self.run_against(self.cataloged(releaseTrigger=refused))
                self.assertIn(
                    f"Fixture: releaseTrigger '{refused}' invalid or missing ({expected})", output
                )

    def test_a_fleet_default_release_trigger_is_refused(self) -> None:
        """No model is a safe default, so the schema drops defaults.releaseTrigger and the unknown-key check refuses it."""
        output = self.run_against(
            self.cataloged(releaseTrigger="bot-push"), defaults={"releaseTrigger": "bot-push"}
        )
        self.assertIn("defaults: unknown key(s) releaseTrigger", output)

    def test_an_operational_repo_names_what_uses_its_checkout(self) -> None:
        """Each shape is judged by the helper, and the gate reports one refusal, which proves the wiring."""
        service = {"kind": "service", "name": "Acme Dashboard"}
        for label, model, declared, expected in (
            ("service", "operational", service, ""),
            ("tool", "operational", {"kind": "tool", "name": "Acme Lighting"}, ""),
            ("maintainer", "operational", {"kind": "maintainer"}, ""),
            ("release", "release", None, ""),
            ("absent", "operational", None, "must declare inPlaceConsumer"),
            ("not an object", "operational", "Acme Dashboard", "must be an object"),
            ("unknown kind", "operational", {"kind": "robot"}, "must be an object"),
            ("no name", "operational", {"kind": "tool"}, "takes a non-empty name"),
            ("blank name", "operational", {"kind": "tool", "name": " "}, "takes a non-empty name"),
            ("stray key", "operational", {**service, "path": "x"}, "takes a non-empty name"),
            ("named maintainer", "operational", {**service, "kind": "maintainer"}, "no key but"),
            ("release with one", "release", service, "is declared with workflowModel 'release'"),
        ):
            with self.subTest(label):
                repo = {} if declared is None else {"inPlaceConsumer": declared}
                errors = validate.in_place_consumer_errors_for_repo(repo, "Fixture", model)
                self.assertEqual(len(errors), 1 if expected else 0, errors)
                self.assertIn(expected, "".join(errors))
        output = self.run_against(self.entry(lineEndings="lf", workflowModel="operational"))
        self.assertIn("Fixture: operational repo must declare inPlaceConsumer", output)

    def test_a_cataloged_repo_declares_its_workflow_model(self) -> None:
        missing = "Fixture: cataloged repo must declare workflowModel (release or operational)"
        self.assertIn(missing, self.run_against(self.cataloged()))
        output = self.run_against(self.cataloged(workflowModel="release"))
        self.assertNotIn("workflowModel", output)

    def test_a_fleet_default_workflow_model_is_refused(self) -> None:
        output = self.run_against(self.cataloged(), defaults={"workflowModel": "release"})
        self.assertIn("defaults: unknown key(s) workflowModel", output)

    def cataloged(self, **overrides: object) -> dict[str, Any]:
        fields: dict[str, object] = {
            "status": "cataloged",
            "classificationPending": None,
            "types": ["python"],
            "consumerModel": "push",
        }
        fields.update(overrides)
        return self.entry(**fields)

    def test_a_types_value_that_is_not_a_list_of_strings_is_refused(self) -> None:
        for value in ({"python": 1}, 5, "python", ["python", 3]):
            with self.subTest(value=value):
                output = self.run_against(
                    self.entry(status="cataloged", classificationPending=None, types=value)
                )
                self.assertIn("Fixture: types must be a list of type-name strings", output)
                self.assertNotIn("Traceback", output)

    def test_a_mixed_types_list_still_checks_its_string_elements(self) -> None:
        output = self.run_against(
            self.entry(
                status="cataloged",
                classificationPending=None,
                types=["pythn", 3],
                profiles={"pythn": "build"},
            )
        )
        self.assertIn("Fixture: types must be a list of type-name strings", output)
        self.assertIn("Fixture: type 'pythn' not defined in project-types.json", output)
        self.assertNotIn("not one of the repo's types", output)

    def test_a_declared_python_profile_is_refused_by_the_loop(self) -> None:
        output = self.run_against(
            self.entry(
                status="cataloged",
                classificationPending=None,
                hasDevelop=True,
                types=["python"],
                profiles={"python": "build"},
            )
        )
        self.assertIn("Fixture: profiles declares 'python'", output)

    def test_a_declared_null_types_names_the_missing_types_remedy(self) -> None:
        entry = self.entry(status="cataloged", classificationPending=None)
        entry["types"] = None
        output = self.run_against(entry)
        self.assertIn("Fixture: cataloged repo has no types (add types or mark it backlog)", output)
        self.assertNotIn("types must be a list", output)

    def test_a_declared_ground_truth_branch_is_checked_by_the_loop(self) -> None:
        self.assertIn(
            "Fixture: groundTruthBranch 'main?ref=x' does not address unencoded",
            self.run_against(self.entry(groundTruthBranch="main?ref=x")),
        )

    def test_a_valid_ground_truth_branch_passes_the_loop(self) -> None:
        output = self.run_against(self.entry(groundTruthBranch="release/2.0"))
        self.assertNotIn("groundTruthBranch", output)

    def test_a_declared_python_directories_is_checked_by_the_loop(self) -> None:
        """A declaration whose types lack 'python' is refused, and the direct-call twin below pins the grammar."""
        self.assertIn(
            "Fixture: pythonDirectories declared but types does not include 'python'",
            self.run_against(self.entry(pythonDirectories=["Tools"])),
        )

    def test_a_valid_python_directories_passes_the_loop(self) -> None:
        output = self.run_against(self.entry(pythonDirectories=["Tools"], types=["python"]))
        self.assertNotIn("pythonDirectories", output)

    def test_the_defaults_key_is_checked_by_the_same_grammar(self) -> None:
        """registry/repos.schema.json patterns this key, so a gate that skipped it would be the looser of the two."""
        self.assertIn(
            "defaults: groundTruthBranch 'a/../../../../../zen' does not address unencoded",
            self.run_against(self.entry(), defaults={"groundTruthBranch": "a/../../../../../zen"}),
        )

    def test_a_valid_defaults_key_passes(self) -> None:
        output = self.run_against(self.entry(), defaults={"groundTruthBranch": "develop"})
        self.assertNotIn("groundTruthBranch", output)

    def test_a_padded_url_is_refused_rather_than_trimmed(self) -> None:
        """The `.strip()` this replaced accepted a value spec/audit.py then addressed with the padding still on."""
        for url in (
            "https://github.com/owner/Fixture ",
            " https://github.com/owner/Fixture",
            "https://github.com/owner/Fixture\n",
        ):
            with self.subTest(url=url):
                self.assertIn(
                    "Fixture: url is not a github.com/<owner>/<repo> URL",
                    self.run_against(self.entry(url=url)),
                )

    def test_a_git_suffixed_url_passes_the_loop(self) -> None:
        """The url is legitimate and the gate always accepted it, so the defect was the slug it produced.

        AuditRepoSlugCase below is what pins the slug; this pins that the gate did not start refusing the url.
        """
        output = self.run_against(self.entry(url="https://github.com/owner/Fixture.git"))
        self.assertNotIn("Fixture: url is not", output)

    def test_a_name_disagreeing_with_its_url_is_refused(self) -> None:
        """repo-config/configure.sh keys the registry on the url's segment, so the entry resolves to nothing there."""
        self.assertIn(
            "Other: name and url disagree, the url naming repo 'Fixture'",
            self.run_against(self.entry(name="Other")),
        )

    def test_agreement_is_case_sensitive(self) -> None:
        """The disagreeing case above differs by more than case, so a casefolded comparison passes it.

        This is the shape that pins the comparison, and it is the one a future loosening would silently admit.
        A case-only mismatch still resolves in configure.sh, so this gate is what refuses it.
        """
        self.assertIn(
            "name and url disagree, the url naming repo 'Fixture'",
            self.run_against(self.entry(name="fixture")),
        )

    def test_agreement_is_measured_after_the_git_suffix_is_stripped(self) -> None:
        """The identity drops a trailing `.git`, so a name must equal what the audit addresses rather than the raw tail."""
        output = self.run_against(self.entry(url="https://github.com/owner/Fixture.git"))
        self.assertNotIn("name and url disagree", output)

    def test_agreement_is_the_names_own_grammar(self) -> None:
        """A name carrying an invisible character is refused with no pattern of its own, since no url segment holds one.

        This is the case a `.strip()` truthiness test admitted. The value is already trimmed, so it passed both name
        checks and then matched no entry in configure.sh or spec/audit.py.
        """
        zero_width = "Fixture\u200b"
        self.assertEqual(zero_width.strip(), zero_width)
        self.assertIn(
            "name and url disagree, the url naming repo 'Fixture'",
            self.run_against(self.entry(name=zero_width)),
        )

    def test_a_name_outside_the_console_code_page_is_reported_as_utf8(self) -> None:
        """A Windows console defaults to an ANSI code page, which cannot encode every character a name may carry.

        The child is given cp1252 on every host. Removing the entry point's UTF-8 reconfigure therefore fails this on Linux
        too. The streams are otherwise UTF-8 already on Linux, and no other case here would notice.
        """
        output = self.run_against(self.entry(name="Fixture\u200b"), ansi_console=True)
        self.assertIn("Fixture\u200b", output)

    def test_a_non_boolean_has_develop_is_refused(self) -> None:
        """spec/audit.py coerces it, so "no" reads as true and [] reads as false while the DRIFT line prints the raw value."""
        coerced: list[object] = ["no", [], 1]
        for declared in coerced:
            with self.subTest(declared=declared):
                self.assertIn(
                    "Fixture: hasDevelop",
                    self.run_against(self.entry(hasDevelop=declared)),
                )

    def test_a_non_boolean_pull_request_check_is_refused(self) -> None:
        """scripts/agent_policy.py reads anything but false as true, so a mistyped false would keep the rule."""
        refused: list[object] = ["false", 0, []]
        for declared in refused:
            with self.subTest(declared=declared):
                self.assertIn(
                    "Fixture: pullRequestCheck",
                    self.run_against(self.entry(pullRequestCheck=declared)),
                )

    def test_a_boolean_pull_request_check_passes(self) -> None:
        for declared in (True, False):
            with self.subTest(declared=declared):
                self.assertNotIn(
                    "pullRequestCheck", self.run_against(self.entry(pullRequestCheck=declared))
                )

    def test_a_declared_false_has_develop_passes(self) -> None:
        """Presence is the test, so the answer for a repo with no develop branch is not read as an undeclared field."""
        self.assertNotIn("hasDevelop", self.run_against(self.entry(hasDevelop=False)))

    def test_a_cataloged_repo_declaring_false_satisfies_the_requirement(self) -> None:
        """The requirement is presence, and a truthiness test would report this legitimate declaration as absent.

        The case above runs on a backlog fixture, where the cataloged-only requirement cannot fire at all. It
        therefore proves the type check and nothing about the requirement. This one is what the truthiness mutant fails.
        """
        output = self.run_against(
            self.entry(
                status="cataloged",
                types=["source-only"],
                consumerModel="pull",
                hasDevelop=False,
                classificationPending=None,
            )
        )
        self.assertNotIn("must declare hasDevelop", output)

    def test_a_cataloged_repo_must_declare_has_develop(self) -> None:
        """Absent, it is coerced to false and audited against the live branch, so omitting it asserts rather than declines."""
        self.assertIn(
            "Fixture: cataloged repo must declare hasDevelop",
            self.run_against(
                self.entry(
                    status="cataloged",
                    types=["source-only"],
                    consumerModel="pull",
                    classificationPending=None,
                )
            ),
        )

    def test_a_required_secret_that_is_not_a_github_secret_name_is_refused(self) -> None:
        """A padded name is reported missing from the actions store on every run, and the unpadded one goes unrequired."""
        # The lower-case pair is the same never-satisfiable shape as the padded one.
        # This is because the store holds upper case and neither declaration can ever match a name in it.
        for declared in (
            " CODECOV_TOKEN",
            "CODECOV_TOKEN ",
            "CODECOV TOKEN",
            "codecov_token",
            "Codecov_Token",
            "1TOKEN",
            "",
            7,
        ):
            with self.subTest(declared=declared):
                self.assertIn(
                    "Fixture: requiredSecrets entry",
                    self.run_against(self.entry(requiredSecrets=[declared])),
                )

    def test_a_github_prefixed_secret_name_is_refused(self) -> None:
        """GitHub refuses to store one, so declaring it collects a finding on every run that nothing retires.

        The name is well formed under the character rule, so this is the clause that refuses it rather than the
        character class. Only the exact `GITHUB_` prefix is reserved, so a name merely starting with those
        letters is still a name a repo can store.
        """
        for declared in ("GITHUB_TOKEN", "GITHUB_"):
            with self.subTest(declared=declared):
                self.assertIn(
                    "Fixture: requiredSecrets entry",
                    self.run_against(self.entry(requiredSecrets=[declared])),
                )
        self.assertNotIn(
            "requiredSecrets entry",
            self.run_against(self.entry(requiredSecrets=["GITHUBBER"])),
        )

    def test_the_secret_names_the_registry_declares_pass(self) -> None:
        output = self.run_against(
            self.entry(requiredSecrets=["CODECOV_TOKEN", "NUGET_USERNAME", "_LEADING"])
        )
        self.assertNotIn("requiredSecrets entry", output)

    def test_a_non_list_required_secrets_is_refused(self) -> None:
        """A bare string would otherwise become a set of its characters, matching no secret name there is."""
        self.assertIn(
            "Fixture: requiredSecrets must be an array of secret names",
            self.run_against(self.entry(requiredSecrets="CODECOV_TOKEN")),
        )

    def test_a_declared_null_list_is_a_wrong_type_rather_than_an_absent_field(self) -> None:
        """`entry.get(key, [])` returns the null rather than the default, so spec/audit.py iterates it and raises.

        The entry helper drops a None value, which is how a case declares a field absent, so both nulls are placed
        directly here. A guard written as `is not None` skips its own check on exactly this shape.
        """
        for key, message in (
            ("requiredSecrets", "requiredSecrets must be an array of secret names"),
            ("driftNotes", "driftNotes must be an array of notes"),
        ):
            with self.subTest(key=key):
                entry = self.entry()
                entry[key] = None
                self.assertIn(f"Fixture: {message}", self.run_against(entry))

    def test_a_malformed_required_secrets_on_a_cataloged_repo_reports_rather_than_raises(
        self,
    ) -> None:
        """The publish cross-check builds a set from the same value, further down the same per-entry iteration.

        Every error prints after the loop has finished. An unguarded set() there therefore raises on the malformed value
        before anything is printed. The operator gets a traceback in place of the message this check appended,
        which is the one finding that would have named the defect.
        """
        output = self.run_against(
            self.entry(
                status="cataloged",
                types=["source-only"],
                consumerModel="pull",
                hasDevelop=True,
                requiredSecrets=7,
                classificationPending=None,
            )
        )
        self.assertNotIn("Traceback", output)
        self.assertIn("Fixture: requiredSecrets must be an array of secret names", output)

    def test_a_non_list_publish_reports_rather_than_raises(self) -> None:
        """The per-entry loop iterates publish, so a null or a number there raised before any error printed."""
        for value in (None, 7):
            with self.subTest(value=value):
                entry = self.entry(
                    status="cataloged",
                    types=["source-only"],
                    consumerModel="pull",
                    hasDevelop=True,
                    classificationPending=None,
                )
                entry["publish"] = value
                output = self.run_against(entry)
                self.assertNotIn("Traceback", output)
                self.assertIn("Fixture: publish must be an array of publish entries", output)

    def test_an_unhashable_required_secret_reports_rather_than_raises(self) -> None:
        """A container-type guard passes a nested list, which then raises on the way into the cross-check's set().

        The non-list case above is a different shape and does not reach this line at all, so it proves nothing
        about it. `set(["a", ["b"]])` raises TypeError: unhashable type: 'list'.
        """
        unhashable: list[list[object]] = [[["CODECOV_TOKEN"]], [{}], [[]]]
        for declared in unhashable:
            with self.subTest(declared=declared):
                output = self.run_against(
                    self.entry(
                        status="cataloged",
                        types=["source-only"],
                        consumerModel="pull",
                        hasDevelop=True,
                        requiredSecrets=declared,
                        classificationPending=None,
                    )
                )
                self.assertNotIn("Traceback", output)
                self.assertIn("Fixture: requiredSecrets entry", output)

    def test_a_schema_that_is_not_valid_utf8_is_reported_rather_than_raised(self) -> None:
        """read_text raises UnicodeDecodeError, a ValueError that is not a JSONDecodeError, so naming that
        subclass alone let it escape the guard and exit on a traceback.
        """
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shutil.copytree(validate.ROOT / "spec", root / "spec")
            copy_host_gate(root)
            (root / "registry").mkdir()
            (root / "registry" / "repos.json").write_text(
                json.dumps({"defaults": {}, "repos": [self.entry()]}), encoding="utf-8"
            )
            (root / "registry" / "repos.schema.json").write_bytes(b'{"a": "\x80"}')
            result = subprocess.run(
                [sys.executable, str(root / "spec" / "validate.py")],
                env={**without_git_location(), "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertNotIn("Traceback", output)
            self.assertIn("repos.schema.json: cannot read the declared property names", output)

    def test_an_unreadable_schema_is_reported_rather_than_raised(self) -> None:
        """The unknown-key check reads the schema, and skipping it silently reads exactly like a clean registry."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shutil.copytree(validate.ROOT / "spec", root / "spec")
            copy_host_gate(root)
            (root / "registry").mkdir()
            (root / "registry" / "repos.json").write_text(
                json.dumps({"defaults": {}, "repos": [self.entry()]}), encoding="utf-8"
            )
            # No repos.schema.json at all, which raises OSError rather than reaching the wrong-shape case.
            result = subprocess.run(
                [sys.executable, str(root / "spec" / "validate.py")],
                env={**without_git_location(), "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertNotIn("Traceback", output)
            self.assertIn("repos.schema.json: cannot read the declared property names", output)

    def test_a_drift_note_that_is_not_a_note_is_refused(self) -> None:
        """spec/audit.py slices each note and runs a regex over it, so a non-string raises mid-run rather than reporting."""
        for declared in (None, 7, "", "   "):
            with self.subTest(declared=declared):
                self.assertIn(
                    "Fixture: driftNotes entry",
                    self.run_against(self.entry(driftNotes=[declared])),
                )

    def test_a_bare_string_drift_notes_is_refused(self) -> None:
        """A duck-typed container test admits it, and its characters are then judged one at a time as notes.

        Its requiredSecrets twin has this case. Without it here only the null shape was covered. A None is
        not iterable either, so that shape does not tell a type test from a container test. The mutant is not silent on
        this input, since the two spaces are refused as empty notes. The assertion is therefore on the message that
        names the whole value rather than on the run being clean.
        """
        self.assertIn(
            "Fixture: driftNotes must be an array of notes",
            self.run_against(self.entry(driftNotes="a single note")),
        )

    def test_a_real_drift_note_passes(self) -> None:
        output = self.run_against(self.entry(driftNotes=["Governance hub; audits its own rules."]))
        self.assertNotIn("driftNotes entry", output)

    def test_an_unknown_key_on_a_repo_entry_is_refused(self) -> None:
        """The schema marks the entry additionalProperties: false and no gate runs the schema, so this is the only reader.

        A misspelled key validates clean otherwise, and the audit reads its own default without ever saying that the
        declaration it was handed went unread.
        """
        self.assertIn(
            "Fixture: unknown key(s) groundTruthBanch",
            self.run_against(self.entry(groundTruthBanch="develop")),
        )

    def test_an_unknown_key_on_the_defaults_object_is_refused(self) -> None:
        self.assertIn(
            "defaults: unknown key(s) groundTruthBanch",
            self.run_against(self.entry(), defaults={"groundTruthBanch": "develop"}),
        )

    def test_the_retired_config_layout_key_is_reported_as_unknown(self) -> None:
        """rulesetsDir and pythonConfig were read by nothing, so the pair was retired rather than wired.

        The unknown-key check is what makes the retirement stick: a re-added entry is reported rather than ignored.
        """
        self.assertIn(
            "Fixture: unknown key(s) configLayout",
            self.run_against(self.entry(configLayout={"rulesetsDir": "repo-config"})),
        )

    def test_a_well_formed_entry_reports_no_unknown_key(self) -> None:
        """The absence half of the check, over the fixture. The live registry's own keys are read by
        RegistrySchemaMirrorCase.test_the_gate_reads_its_key_sets_from_this_schema, which reads repos.json itself.
        """
        self.assertNotIn("unknown key(s)", self.run_against(self.entry()))


class GroundBranchReaderCase(unittest.TestCase):
    """No reader of a repo's ground-truth branch resolves the field itself.

    The defect this pins is a resolve that was correct and unreached. A reader resolving the key itself consults
    no registry defaults, so a declared `defaults.groundTruthBranch` validated clean and was read by nothing.
    That is the defect whatever shape the resolve takes. Refusing the read is one rule where naming the
    shapes was an enumeration that kept leaving a gap. It is stated as a property of any reader rather than as a history
    of the files READERS names. This is because the history differs per file and pinning it here bought nothing.
    Three attempts to state it precisely each shipped a different false claim about spec/audit.py, while the rule
    itself never depended on which file carried what.

    What this cannot establish is that a call which does reach the function passes it anything useful.
    `ground_branch_of(entry, branch, None)` reads the same in source as the wired call and consults no defaults,
    and source text cannot tell the two apart. That gap is covered behaviorally where it can be:
    spec/workflow_reuse.py's --selftest resolves through its injected reader and fails if its site stops
    consulting the defaults, and tests/test_audit_helpers.py's ground cases pin the function's three steps. The remaining
    sites need a live GitHub API, so that gap is open at each of them and this rule does not close it.
    The rule refuses a reader resolving the key, which a call passing nothing useful is not.
    """

    READERS = (
        "spec/audit.py",
        "spec/fidelity_honesty.py",
        "spec/resolve_secrets.py",
        "spec/workflow_reuse.py",
    )
    FUNCTION = "ground_branch_of"
    KEY = "groundTruthBranch"

    def test_no_reader_resolves_the_key_itself(self) -> None:
        """`.get(key, "main")`, `.get(key) or "main"` and a bare subscript each resolve it without the defaults."""
        for rel in self.READERS:
            tree = ast.parse((validate.ROOT / rel).read_text(encoding="utf-8"))
            exempt: set[int] = set()
            for node in ast.walk(tree):
                # The function's own body is where the key is resolved rather than read through it.
                # A self-test is exempt beside it because it reads the key to print what it resolved, which is not a production resolve.
                # A fixture declaring the key as a dict-literal entry matches neither branch below, so no exemption is needed for one.
                if isinstance(node, ast.FunctionDef) and (
                    node.name == self.FUNCTION or node.name.startswith("_selftest")
                ):
                    exempt |= {id(n) for n in ast.walk(node)}
            for node in ast.walk(tree):
                if id(node) in exempt:
                    continue
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    reads_key = node.func.attr == "get" and any(
                        isinstance(a, ast.Constant) and a.value == self.KEY for a in node.args
                    )
                elif isinstance(node, ast.Subscript):
                    reads_key = (
                        isinstance(node.slice, ast.Constant) and node.slice.value == self.KEY
                    )
                else:
                    continue
                self.assertFalse(
                    reads_key,
                    f"{rel}:{node.lineno} resolves '{self.KEY}' itself instead of through "
                    f"audit.{self.FUNCTION}(), so it consults no registry defaults",
                )

    def test_the_one_definition_still_takes_the_defaults(self) -> None:
        """A guard against the rule above being satisfied by deleting the resolve rather than routing it."""
        # The definition moved to spec/secret_names.py so the provisioning reads the branch the audit reads, and audit re-exports it.
        tree = ast.parse((validate.ROOT / "spec" / "secret_names.py").read_text(encoding="utf-8"))
        found = [
            n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == self.FUNCTION
        ]
        self.assertEqual(
            len(found), 1, "spec/secret_names.py no longer defines exactly one ground_branch_of()"
        )
        self.assertEqual([a.arg for a in found[0].args.args], ["entry", "branch", "defaults"])


class ShortNameCase(unittest.TestCase):
    """A registry shortName is the planned owner token of a host secret stem, so the gate holds its shape and value."""

    PINS: ClassVar[dict[str, str]] = {"Alpha-Repo": "alpha", "Beta": "beta"}

    def check(self, *entries: dict[str, object]) -> list[str]:
        return validate.short_name_errors(list(entries), self.PINS)

    def alpha(self, **overrides: object) -> dict[str, object]:
        return {"name": "Alpha-Repo", "shortName": "alpha", **overrides}

    def test_a_pinned_short_name_passes(self) -> None:
        self.assertEqual(self.check(self.alpha(), {"name": "Beta", "shortName": "beta"}), [])

    def test_a_digit_is_part_of_the_shape(self) -> None:
        self.assertEqual(
            validate.short_name_errors([{"name": "Beta", "shortName": "b3"}], {"Beta": "b3"}), []
        )

    def test_an_absent_short_name_is_refused(self) -> None:
        self.assertEqual(self.check({"name": "Beta"}), ["Beta: missing 'shortName'"])

    def test_every_shape_outside_the_grammar_is_refused(self) -> None:
        for value in ("Alpha", "al_pha", "al-pha", "", "alpha\n", 5, None):
            with self.subTest(value=value):
                errors = self.check(self.alpha(shortName=value))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(validate.SHORT_NAME_SHAPE, errors[0])

    def test_a_reserved_token_is_refused(self) -> None:
        for token in ("github", "fleet", "repository"):
            with self.subTest(token=token):
                errors = self.check({"name": "Other", "shortName": token})
                self.assertIn(f"Other: shortName '{token}' is a reserved token", errors)

    def test_a_short_name_two_entries_declare_is_refused(self) -> None:
        errors = self.check(self.alpha(), {"name": "Beta", "shortName": "alpha"})
        self.assertIn("Beta: shortName 'alpha' is already held by Alpha-Repo", errors)

    def test_the_lowercased_name_of_another_entry_is_refused(self) -> None:
        errors = self.check(self.alpha(shortName="beta"), {"name": "Beta", "shortName": "other"})
        self.assertIn("Alpha-Repo: shortName 'beta' is another entry's repository name", errors)

    def test_the_own_lowercased_name_of_an_entry_is_allowed(self) -> None:
        pins = {"Beta": "beta"}
        self.assertEqual(
            validate.short_name_errors([{"name": "Beta", "shortName": "beta"}], pins), []
        )

    def test_a_change_to_a_pinned_short_name_is_a_migration(self) -> None:
        errors = self.check(self.alpha(shortName="renamed"))
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("differs from its pinned 'alpha'", errors[0])
        self.assertIn("migration needing the maintainer", errors[0])

    def test_an_entry_with_no_pin_is_refused(self) -> None:
        errors = self.check({"name": "Gamma", "shortName": "gamma"})
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Gamma: shortName 'gamma' has no line in", errors[0])

    def test_an_entry_with_no_usable_name_is_left_to_the_registry_loop(self) -> None:
        self.assertEqual(
            validate.short_name_errors([{"shortName": "alpha"}, "bare"], self.PINS), []
        )

    def test_the_live_registry_is_clean_and_every_entry_is_pinned(self) -> None:
        registry: dict[str, Any] = validate.load("registry/repos.json")
        self.assertEqual(validate.short_name_errors(registry["repos"]), [])
        self.assertEqual(
            {e["name"]: e["shortName"] for e in registry["repos"]}, validate.SHORT_NAME_PINS
        )

    def test_the_schema_requires_the_field(self) -> None:
        schema: dict[str, Any] = validate.load("registry/repos.schema.json")
        self.assertIn("shortName", schema["$defs"]["repo"]["required"])

    def test_the_gate_reports_a_refused_short_name_from_main(self) -> None:
        """Calling the helper proves the rules and leaves the wiring unproven, so the real script runs here."""
        fixture = {
            "defaults": {"groundTruthBranch": "main"},
            "repos": [
                {
                    "name": "Fixture",
                    "shortName": "NotValid",
                    "url": "https://github.com/owner/Fixture",
                    "status": "backlog",
                    "classificationPending": True,
                }
            ],
        }

        def write_registry(root: Path) -> None:
            (root / "registry" / "repos.json").write_text(json.dumps(fixture), encoding="utf-8")

        output = run_gate_on_files({}, write_registry)
        self.assertIn(f"Fixture: shortName 'NotValid' must be {validate.SHORT_NAME_SHAPE}", output)


class RegistrySchemaMirrorCase(unittest.TestCase):
    """registry/repos.schema.json is advisory, since no gate runs it, so its patterns answer to spec/validate.py.

    Two obligations, and they are different obligations. A pattern the schema copies from validate.py must stay
    byte-identical to it, or the editor and the gate drift apart silently. A pattern the schema states on its own
    must never refuse a value validate.py accepts. This is because an editor rejecting a valid registry is the direction
    an earlier attempt was reverted for.
    """

    PORTABLE_END = r"(?![\s\S])"

    def setUp(self) -> None:
        self.schema: dict[str, Any] = json.loads(
            (validate.ROOT / "registry" / "repos.schema.json").read_text(encoding="utf-8")
        )
        self.props = self.schema["$defs"]["repo"]["properties"]
        self.env_props = self.props["environments"]["items"]["properties"]

    def assert_portable(self, pattern: str) -> None:
        r"""The two constructs measured to mean different things in Python re and ECMA-262, refused by shape.

        `$` matches before a trailing newline in Python and only at the end in ECMA-262. So `"main\n"` satisfies a
        `$`-anchored pattern in one engine and not the other. `\s` and `\S` name different sets, ECMA-262's
        whitespace including U+FEFF where Python's does not. Their union is every character in both engines. That
        is what makes the `(?![\s\S])` terminator itself portable and why it is excluded from the body checked here.
        """
        self.assertTrue(pattern.startswith("^"), pattern)
        self.assertTrue(pattern.endswith(self.PORTABLE_END), pattern)
        body = pattern[: -len(self.PORTABLE_END)].replace(r"[\s\S]", "")
        for construct in ("$", "\\s", "\\S"):
            self.assertNotIn(construct, body, pattern)

    def test_the_copied_patterns_are_byte_identical_to_the_validator(self) -> None:
        for pattern, constant in (
            (self.schema["$defs"]["environmentName"]["pattern"], validate.ENVIRONMENT_NAME_PATTERN),
            (self.env_props["branches"]["items"]["pattern"], validate.DEPLOYMENT_BRANCH_PATTERN),
            (
                self.schema["$defs"]["groundTruthBranch"]["pattern"],
                validate.GROUND_TRUTH_BRANCH_PATTERN,
            ),
            (
                self.props["requiredSecrets"]["items"]["pattern"],
                validate.SECRET_NAME_PATTERN,
            ),
            (
                self.schema["$defs"]["environmentStoreNames"]["items"]["pattern"],
                validate.SECRET_NAME_PATTERN,
            ),
            (self.props["shortName"]["pattern"], validate.SHORT_NAME_PATTERN),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(pattern, constant)

    def test_the_schema_enums_equal_the_validator_vocabularies(self) -> None:
        """Each enum the schema states for a selector or policy field is the tuple validate.py checks against.

        An editor admitting a value the gate refuses is the drift this class exists to stop. So a retired value, such
        as the `none` release trigger, cannot return in one file alone.
        """
        defs = self.schema["$defs"]
        self.assertEqual(defs["releaseTrigger"]["enum"], list(validate.RELEASE_TRIGGERS))
        self.assertEqual(defs["workflowModel"]["enum"], list(validate.WORKFLOW_MODELS))
        self.assertEqual(defs["branchPolicy"]["enum"], list(validate.BRANCH_POLICIES))
        self.assertEqual(self.props["consumerModel"]["enum"], list(validate.CONSUMER_MODELS))
        self.assertEqual(
            self.props["publicInteraction"]["enum"], list(validate.PUBLIC_INTERACTIONS)
        )
        kind = self.props["inPlaceConsumer"]["properties"]["kind"]
        self.assertEqual(kind["enum"], list(validate.IN_PLACE_CONSUMER_KINDS))

    def test_the_schema_declares_no_retired_key(self) -> None:
        """configLayout was retired rather than wired, and the gate's unknown-key check reads this list.

        A key left here would keep an entry declaring it validating clean, which is the state the retirement ended.
        """
        self.assertNotIn("configLayout", self.props)

    def test_the_gate_reads_its_key_sets_from_this_schema(self) -> None:
        """Every key the live registry declares resolves here, so the two objects the gate checks are in step."""
        registry: dict[str, Any] = json.loads(
            (validate.ROOT / "registry" / "repos.json").read_text(encoding="utf-8")
        )
        declared: set[str] = {k for entry in registry["repos"] for k in entry}
        self.assertEqual(declared - set(self.props), set())
        defaults_props = set(self.schema["properties"]["defaults"]["properties"])
        self.assertEqual(set(registry.get("defaults", {})) - defaults_props, set())

    def test_both_ground_truth_branch_fields_reach_the_one_definition(self) -> None:
        """Two literals would let the defaults entry and the per-repo entry drift, and they feed the same readers."""
        ref = {"$ref": "#/$defs/groundTruthBranch"}
        self.assertEqual(self.props["groundTruthBranch"], ref)
        self.assertEqual(
            self.schema["properties"]["defaults"]["properties"]["groundTruthBranch"], ref
        )

    def every_pattern(self) -> set[str]:
        found: set[str] = set()

        def walk(node: object) -> None:
            if isinstance(node, dict):
                if isinstance(node.get("pattern"), str):
                    found.add(node["pattern"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(self.schema)
        self.assertTrue(found)
        return found

    def test_every_pattern_in_the_schema_is_written_in_what_both_engines_share(self) -> None:
        for pattern in self.every_pattern():
            with self.subTest(pattern=pattern):
                self.assert_portable(pattern)

    def test_both_engines_agree_on_every_pattern_over_a_corpus(self) -> None:
        """assert_portable checks three constructs by shape, and this executes the patterns in the other engine.

        Node is what an editor's JSON language service uses, so it is the engine the schema actually meets. A host
        without node skips this rather than failing, since the shape check above still binds everywhere.

        A probe that times out skips too, since a cold start on a slow runner is no verdict on the patterns. A
        pattern that backtracks without end cannot hide behind that skip, since Python matches the corpus first.
        """
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed, so the ECMA-262 side cannot be executed here")
        patterns = sorted(self.every_pattern())
        corpus = [
            "pypi",
            "pypi ",
            " pypi",
            "pypi\n",
            "pypi\r\n",
            "\npypi",
            "pypi\u200b",
            "\ufeffpypi",
            "pypi\u00a0",
            "pypi\u180e",
            "pypi\u2060",
            "pypi\u00ad",
            "pypi\u2028",
            "pypi\u2029",
            "pypi\u1680",
            "pypi\u3000",
            "pypi\u0085",
            "",
            " ",
            "prod env",
            "releases/*",
            "main",
            "feature/*",
            "v1.*",
            "pypi\tx",
            "caf\u00e9",
            "a",
            "release/2.0",
            "main?ref=develop",
            "main?ref",
            "main#x",
            "main%2F",
            "/main",
            "main/",
            "main.",
            ".main",
            "a..b",
            "a/../b",
            "~x",
            "_wip",
            "wip-",
            "A short tagline.",
            "Runs at 40\u00b0C",
            "tabbed\t",
            "two\nlines",
        ]
        want = {p: [bool(re.search(p, c)) for c in corpus] for p in patterns}
        probe = (
            "const [pats, cases] = JSON.parse(process.argv[1]);"
            "console.log(JSON.stringify(Object.fromEntries("
            "pats.map(p => [p, cases.map(c => new RegExp(p).test(c))]))));"
        )
        try:
            result = subprocess.run(
                [node, "-e", probe, json.dumps([patterns, corpus])],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=True,
            )
        except subprocess.TimeoutExpired:
            self.skipTest("node timed out, which is no verdict on the patterns")
        self.assertEqual(json.loads(result.stdout), want)

    def test_a_timed_out_corpus_probe_skips_rather_than_failing(self) -> None:
        """A real timeout takes a minute, so the probe is made to raise one rather than to be slow.

        Node refusing a pattern exits non-zero, and that still fails, so a widened skip is caught too.
        """

        def probe(side_effect: BaseException) -> unittest.TestResult:
            result = unittest.TestResult()
            with (
                unittest.mock.patch.object(shutil, "which", return_value="node"),
                unittest.mock.patch.object(subprocess, "run", side_effect=side_effect),
            ):
                type(self)("test_both_engines_agree_on_every_pattern_over_a_corpus").run(result)
            return result

        timed_out = probe(subprocess.TimeoutExpired("node", 60))
        self.assertEqual([], timed_out.failures + timed_out.errors)
        self.assertEqual(1, len(timed_out.skipped))
        self.assertIn("node timed out", timed_out.skipped[0][1])
        refused = probe(subprocess.CalledProcessError(1, "node"))
        self.assertEqual([], refused.skipped)
        self.assertEqual(1, len(refused.errors))

    def test_the_description_pattern_never_refuses_what_the_validator_accepts(self) -> None:
        """The schema's own statement rather than a copy, so the direction is what has to hold.

        A tier-2 or tier-3 non-ASCII character is legitimate in a description, and no portable positive grammar
        enumerates one. So this pattern states less than description_errors() does on purpose.
        """
        pattern = re.compile(self.props["description"]["pattern"])
        # Split rather than filtered by the validator's own verdict, so that every entry carries an assertion.
        # A later tightening of description_errors() then fails the split instead of silently retiring the entry it moved.
        accepted = [
            "A short tagline.",
            "Runs at 40 degrees C +/- 2",
            "Runs at 40\u00b0C",
            "A tagline with  two spaces",
            "zero\u200bwidth",
            "\ufeffbom",
        ]
        refused = [" padded", "padded ", "two\nlines", "trailing newline\n", "\ttabbed", "tabbed\t"]
        for desc in accepted:
            with self.subTest(accepted=desc):
                self.assertEqual(validate.description_errors("Fixture", desc), [])
                self.assertIsNotNone(pattern.search(desc))
        for desc in refused:
            with self.subTest(refused=desc):
                self.assertNotEqual(validate.description_errors("Fixture", desc), [])

    def test_the_description_pattern_refuses_a_trailing_newline(self) -> None:
        """The bug the `$` anchor carried: `$` matches just before one in Python, so check-jsonschema accepted a
        value description_errors() refuses. An ECMA-262 editor refused the same value. Two engines, two answers.
        """
        pattern = self.props["description"]["pattern"]
        self.assertIsNone(re.compile(pattern).search("A short tagline.\n"))
        self.assertIsNotNone(re.compile("^\\S(?:[^\\n\\r]*\\S)?$").search("A short tagline.\n"))


class RegistryUrlIdentityCase(unittest.TestCase):
    """The url is what spec/audit.py turns into every request path, so one parse serves both."""

    def test_the_shapes_the_fleet_declares_resolve(self) -> None:
        self.assertEqual(
            validate.github_identity("https://github.com/ptr727/ProjectTemplate"),
            "ptr727/ProjectTemplate",
        )
        self.assertEqual(
            validate.github_identity("https://github.com/ptr727/ProjectTemplate/"),
            "ptr727/ProjectTemplate",
        )

    def test_a_url_the_consumer_could_not_address_resolves_to_none(self) -> None:
        for url in (
            "http://github.com/ptr727/ProjectTemplate",
            "https://github.com/ptr727",
            "https://gitlab.test/ptr727/ProjectTemplate",
            "https://github.com/ptr727/ProjectTemplate ",
            " https://github.com/ptr727/ProjectTemplate",
            "https://github.com/ptr727/ProjectTemplate\n",
            "https://github.com/ptr727/ProjectTemplate.git\n",
            "https://github.com/ptr727/Project Template",
            "https://github.com/ptr727:x/ProjectTemplate",
            "https://github.com/ptr727/ProjectTemplate?x=1",
            None,
            42,
        ):
            with self.subTest(url=url):
                self.assertIsNone(validate.github_identity(url))

    def test_a_dot_only_segment_resolves_to_none(self) -> None:
        """Measured against the live API: `repos/../rate_limit` returns 200 with the rate-limit document.

        GitHub decodes and then normalizes a dot segment, and `repos/%2e%2e/rate_limit` returns 200 the same way.
        Percent-encoding is therefore no defense, and the value has to be refused before it is ever addressed.
        The two positions are refused by different halves of the grammar. The owner is refused by its character class
        and the repo by the guard after it. Both are therefore listed here rather than left to whichever half happens
        to hold.
        """
        for url in (
            "https://github.com/../rate_limit",
            "https://github.com/./x",
            "https://github.com/../..",
            "https://github.com/a/..",
            "https://github.com/a/.",
            "https://github.com/a/...",
        ):
            with self.subTest(url=url):
                self.assertIsNone(validate.github_identity(url))

    def test_a_dot_bearing_name_that_is_not_a_dot_segment_still_resolves(self) -> None:
        """Only `.` and `..` normalize, so refusing every dot would refuse three names GitHub actually holds."""
        for url, want in (
            ("https://github.com/owner/.github", "owner/.github"),
            ("https://github.com/owner/v1.0", "owner/v1.0"),
            ("https://github.com/owner/a..b", "owner/a..b"),
        ):
            with self.subTest(url=url):
                self.assertEqual(validate.github_identity(url), want)

    def test_a_git_suffix_resolves_to_the_identity_the_consumer_addresses(self) -> None:
        """The suffix used to survive into the request. GITHUB_URL_RE makes `.git` optional and strips it for the
        identity, while spec/audit.py's repo_slug() took the last two raw path segments and addressed
        `repos/ptr727/ProjectTemplate.git/...`. One parse is what makes those the same string.
        """
        self.assertEqual(
            validate.github_identity("https://github.com/ptr727/ProjectTemplate.git"),
            "ptr727/ProjectTemplate",
        )


class AuditRepoSlugCase(unittest.TestCase):
    """spec/audit.py's repo_slug() is the consumer the url grammar exists for."""

    def setUp(self) -> None:
        self.audit = audit

    def test_a_git_suffixed_url_addresses_the_clean_slug(self) -> None:
        """Taking the last two path segments sent every read to `repos/owner/Fixture.git/...`."""
        self.assertEqual(
            self.audit.repo_slug({"url": "https://github.com/owner/Fixture.git"}), "owner/Fixture"
        )

    UNPARSEABLE = (
        "git@github.com:owner/Fixture.git",
        "http://github.com/owner/Fixture",
        "https://gitlab.test/owner/Fixture",
        "https://github.com/owner/Fixture?tab=readme",
        "https://github.com/owner/Fixture#readme",
        "https://github.com/../rate_limit",
    )

    def test_a_url_the_grammar_refuses_answers_with_a_sentinel_rather_than_raising(self) -> None:
        """spec/fidelity_honesty.py and spec/workflow_reuse.py call this on every entry with no handler.

        Raising would abort a whole fleet report over one malformed entry. That entry instead 404s and lands in the
        unreadable bucket beside its healthy siblings. So the gate refuses such a url and this stays generous.
        """
        for url in self.UNPARSEABLE:
            with self.subTest(url=url):
                self.assertIsNone(validate.github_identity(url))
                self.assertEqual(
                    self.audit.repo_slug({"url": url, "name": "Fixture"}),
                    f"{self.audit.UNRESOLVED_OWNER}/Fixture",
                )

    def test_no_fallback_slug_is_built_out_of_the_url_it_could_not_parse(self) -> None:
        """Taking the url's last two path segments produced a plausible slug rather than a failing one.

        `https://gitlab.test/owner/Repo` became `owner/Repo` and read that repository on github.com. A `?` in the
        url survived into the value, where `repos/owner/Repo?tab=readme/branches/main` is a request to
        `repos/owner/Repo` with the rest as a query string. Both address something other than what was declared.
        """
        for url in self.UNPARSEABLE:
            with self.subTest(url=url):
                slug = self.audit.repo_slug({"url": url, "name": "Declared"})
                self.assertNotIn("owner", slug)
                self.assertNotIn("Fixture", slug)
                for char in ("?", "#"):
                    self.assertNotIn(char, slug, slug)

    def test_every_fallback_slug_is_two_segments_that_cannot_name_a_repository(self) -> None:
        """A one-segment slug shifts every later path component up one.

        `repos/Fixture/git/trees/<sha>` reads owner `Fixture` and repository `git`, and a name that is nothing but
        dots normalizes away, so `repos/<owner>/../branches/main` reads `repos/branches/main`. Both address something,
        which is worse than a 404 for a value that could not be parsed at all.
        """
        entries: list[dict[str, object]] = [
            {"url": u, "name": n}
            for u in self.UNPARSEABLE
            for n in ("Fixture", "..", ".", "A/B", "")
        ]
        entries += [{"name": "Fixture"}, {"url": None, "name": ".."}, {"url": 42}, {}]
        for entry in entries:
            with self.subTest(entry=entry):
                slug = self.audit.repo_slug(entry)
                owner, _, repo = slug.partition("/")
                self.assertEqual(owner, self.audit.UNRESOLVED_OWNER)
                self.assertIn(
                    "_", owner, "an owner GitHub could hold would collide with a real one"
                )
                self.assertNotEqual(repo, "")
                self.assertNotEqual(repo.strip("."), "", f"{slug} carries a dot segment")

    def test_the_branch_override_is_held_to_the_registry_grammar(self) -> None:
        """The override reaches the same path segment and `?ref=` value the declared field does.

        Run as the real script, since the guard lives in `main()` and `--selftest` returns before it. It precedes the
        first read, so this makes no network call.
        """
        for bad in ("a/../../../../../zen", "main?per_page=1", "main#x", "main "):
            with self.subTest(bad=bad):
                result = subprocess.run(
                    [sys.executable, str(validate.ROOT / "spec" / "audit.py"), "--branch", bad],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                    timeout=60,
                    check=False,
                    cwd=validate.ROOT,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("does not address unencoded", result.stderr)

    def test_the_override_message_states_the_one_shape(self) -> None:
        """Two hand-written shape sentences would drift, and the grammar is stated in words exactly once."""
        result = subprocess.run(
            [sys.executable, str(validate.ROOT / "spec" / "audit.py"), "--branch", "main?x"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=60,
            check=False,
            cwd=validate.ROOT,
        )
        self.assertIn(validate.GROUND_TRUTH_BRANCH_SHAPE, result.stderr)
        self.assertIn(
            validate.GROUND_TRUTH_BRANCH_SHAPE,
            validate.ground_truth_branch_errors_for_repo({"groundTruthBranch": "main?x"}, "F")[0],
        )


class RegistryGroundTruthBranchCase(unittest.TestCase):
    """A declared groundTruthBranch is concatenated raw into a path segment and a `?ref=` query value."""

    def errors(self, value: object) -> list[str]:
        return validate.ground_truth_branch_errors_for_repo({"groundTruthBranch": value}, "Fixture")

    def test_an_absent_key_produces_no_errors(self) -> None:
        self.assertEqual(validate.ground_truth_branch_errors_for_repo({}, "Fixture"), [])

    def test_the_branch_names_a_fleet_repo_declares_are_accepted(self) -> None:
        for value in (
            "main",
            "develop",
            "release/2.0",
            "v1",
            "feature/JIRA-123",
            "_wip",
            "wip-",
            "a.b",
        ):
            with self.subTest(value=value):
                self.assertEqual(self.errors(value), [])

    def test_a_value_that_would_re_parse_the_url_is_rejected(self) -> None:
        """`?` and `#` do not fail the request, they send a different one. That is why the url field's own grammar
        excludes both and why a value landing in the same URLs has to as well.
        """
        for value in (
            "main?ref=develop",
            "main?ref",
            "main?",
            "main#x",
            "main#",
            "main branch",
            "main%2F",
            "main+x",
            "",
            "/main",
            "main/",
            "main.",
            ".main",
            "a..b",
            "..",
            "a/../b",
            "x/..",
            "~x",
            "main~1",
        ):
            with self.subTest(value=value):
                self.assertEqual(len(self.errors(value)), 1)

    def test_a_non_string_is_rejected_rather_than_read_as_absent(self) -> None:
        for value in (None, 42, ["main"]):
            with self.subTest(value=value):
                self.assertEqual(len(self.errors(value)), 1)


class RegistryPythonDirectoriesCase(unittest.TestCase):
    """A declared pythonDirectories entry must already be the canonical form
    .github/actions/python-directories/python_directories.py's normalize() would resolve it to. This is because
    spec/audit.py's cross-check compares the registry value against a caller's declaration with no
    further normalization on the registry side.

    Illustrative directory names throughout ("Tools", "Sub") are constructed, never a real repo's own.
    """

    def errors(self, dirs: object, types: list[str] | None = None) -> list[str]:
        entry: dict[str, object] = {"pythonDirectories": dirs}
        if types is not None:
            entry["types"] = types
        return validate.python_directories_errors_for_repo(entry, "Fixture")

    def test_an_absent_key_produces_no_errors(self) -> None:
        self.assertEqual(validate.python_directories_errors_for_repo({}, "Fixture"), [])

    def test_a_normalized_directory_with_the_python_type_passes(self) -> None:
        self.assertEqual(self.errors(["Tools"], types=["python"]), [])

    def test_a_tab_is_rejected(self) -> None:
        errors = self.errors(["Too\tls"], types=["python"])
        self.assertEqual(1, len(errors))
        self.assertIn("tab", errors[0])

    def test_a_nested_normalized_directory_passes(self) -> None:
        self.assertEqual(self.errors(["Tools/Sub"], types=["python"]), [])

    def test_an_empty_array_is_rejected(self) -> None:
        self.assertEqual(len(self.errors([], types=["python"])), 1)

    def test_a_non_array_is_rejected(self) -> None:
        for value in ("Tools", None, 42):
            with self.subTest(value=value):
                self.assertEqual(len(self.errors(value, types=["python"])), 1)

    def test_a_non_string_element_is_rejected(self) -> None:
        self.assertEqual(len(self.errors([42], types=["python"])), 1)

    def test_an_empty_or_whitespace_element_is_rejected(self) -> None:
        for value in ("", "   ", "\t"):
            with self.subTest(value=value):
                self.assertEqual(len(self.errors([value], types=["python"])), 1)

    def test_a_padded_element_is_rejected_rather_than_trimmed(self) -> None:
        for value in (" Tools", "Tools "):
            with self.subTest(value=value):
                self.assertEqual(len(self.errors([value], types=["python"])), 1)

    def test_a_leading_slash_is_rejected(self) -> None:
        self.assertEqual(len(self.errors(["/Tools"], types=["python"])), 1)

    def test_a_backslash_is_rejected(self) -> None:
        self.assertEqual(len(self.errors(["Tools\\Sub"], types=["python"])), 1)

    def test_a_dot_dot_segment_is_rejected(self) -> None:
        self.assertEqual(len(self.errors(["Tools/../Sub"], types=["python"])), 1)

    def test_a_value_differing_from_its_own_normpath_is_rejected(self) -> None:
        for value in ("Tools/", "./Tools", "Tools//Sub", "Tools/."):
            with self.subTest(value=value):
                self.assertEqual(len(self.errors([value], types=["python"])), 1)

    def test_a_duplicate_entry_is_rejected(self) -> None:
        self.assertEqual(len(self.errors(["Tools", "Tools"], types=["python"])), 1)

    def test_declared_without_the_python_type_is_rejected(self) -> None:
        self.assertIn(
            "Fixture: pythonDirectories declared but types does not include 'python'",
            self.errors(["Tools"], types=["docs"]),
        )

    def test_declared_with_no_types_at_all_is_rejected(self) -> None:
        self.assertEqual(len(self.errors(["Tools"])), 1)


class InvestigateTrackingCase(unittest.TestCase):
    """`investigate` is the one disposition naming no outcome, so it names where its decision is being made."""

    def errors(self, entry: dict[str, Any]) -> list[str]:
        return validate.investigate_tracking_errors("gap 'pyproject.toml'", entry)

    def test_a_null_tracking_value_is_rejected(self) -> None:
        self.assertEqual(
            self.errors({"disposition": "investigate", "tracking": None}),
            [
                "divergences.json: gap 'pyproject.toml' disposition 'investigate' requires a non-empty tracking value naming where the pending decision is being made, such as 'owner/repo#123'. Where no decision is pending, record the disposition that names the outcome rather than a tracking value written to satisfy this check"
            ],
        )

    def test_an_absent_tracking_key_is_rejected_rather_than_read_as_tracked(self) -> None:
        self.assertEqual(len(self.errors({"disposition": "investigate"})), 1)

    def test_a_whitespace_only_tracking_value_is_rejected(self) -> None:
        """A blank string satisfies the string type the schema declares while naming nothing."""
        self.assertEqual(len(self.errors({"disposition": "investigate", "tracking": "   "})), 1)

    def test_a_tracked_entry_is_accepted(self) -> None:
        self.assertEqual(
            self.errors({"disposition": "investigate", "tracking": "owner/repo#123"}),
            [],
        )

    def test_every_other_disposition_may_leave_tracking_null(self) -> None:
        """The requirement is scoped to the disposition that defers, not applied to the whole vocabulary."""
        for disposition in ("re-vendor", "track", "accepted", "upstream-candidate", "retire"):
            with self.subTest(disposition=disposition):
                self.assertEqual(self.errors({"disposition": disposition, "tracking": None}), [])


class PlaceholderErrorsCase(unittest.TestCase):
    """A declared placeholder has to occur in the file a carrier fills it in from."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "GUIDE.md").write_text("Reach <owner> on <repo>.\n", encoding="utf-8")

    def errors(self, **fields: object) -> list[str]:
        return validate.placeholder_errors(self.root, [{"path": "GUIDE.md", **fields}])

    def test_tokens_the_canonical_holds_pass(self) -> None:
        self.assertEqual(self.errors(placeholders=["<owner>", "<repo>"]), [])

    def test_a_token_the_canonical_dropped_is_named(self) -> None:
        self.assertEqual(
            self.errors(placeholders=["<owner>", "<N>"]),
            ["files.json: GUIDE.md placeholder '<N>' does not occur in GUIDE.md"],
        )

    def test_an_entry_declaring_none_is_ignored(self) -> None:
        self.assertEqual(self.errors(), [])

    def test_the_reference_outranks_the_path_as_canonical(self) -> None:
        (self.root / "snippet.md").write_text("Only <N> here.\n", encoding="utf-8")
        self.assertEqual(self.errors(placeholders=["<N>"], reference="snippet.md"), [])

    def test_the_intent_ref_rationale_is_not_searched(self) -> None:
        (self.root / "rules.md").write_text("Only <N> here.\n", encoding="utf-8")
        self.assertEqual(
            self.errors(placeholders=["<N>"], intentRef="rules.md#a-section"),
            ["files.json: GUIDE.md placeholder '<N>' does not occur in GUIDE.md"],
        )

    def test_a_missing_canonical_is_reported(self) -> None:
        self.assertEqual(
            self.errors(placeholders=["<N>"], reference="absent.md"),
            ["files.json: GUIDE.md declares placeholders but absent.md is not a file"],
        )

    def test_a_malformed_list_is_reported_rather_than_crashing(self) -> None:
        for value in ("<owner>", ["<owner>", 3]):
            with self.subTest(value=value):
                self.assertEqual(
                    self.errors(placeholders=value),
                    ["files.json: GUIDE.md placeholders must be an array of strings"],
                )

    def test_the_shipped_manifest_is_clean(self) -> None:
        baseline: list[dict[str, Any]] = validate.load("spec/files.json")["baseline"]
        self.assertEqual(validate.placeholder_errors(validate.ROOT, baseline), [])

    def test_the_gate_reaches_the_shipped_manifest(self) -> None:
        """Deleting the call site leaves every helper test above green, so run the gate's own entry point."""
        marker = "files.json: fixture placeholder error"
        out = io.StringIO()
        with (
            unittest.mock.patch.object(validate, "placeholder_errors", return_value=[marker]),
            contextlib.redirect_stdout(out),
        ):
            status = validate.main([])
        self.assertEqual(status, 1)
        self.assertIn(marker, out.getvalue())


class DroppedCarryCase(unittest.TestCase):
    """A carried file the manifest drops and the audit cannot see owes a gaps row, since nothing else reports its copies."""

    PINS = frozenset({"KEPT.md", "GONE.md", "HOSTED.md"})
    TREE: ClassVar[dict[str, Any]] = {
        "source": "src",
        "target": "lib/fleet",
        "include": ["**/*"],
        "prune": True,
    }

    def errors(
        self,
        baseline: set[str],
        gaps: dict[str, str],
        pins: frozenset[str] = PINS,
    ) -> list[str]:
        tracked = {"HOSTED.md", "src/SHADOW.md", "tests/OWNED.md"}
        return validate.dropped_carry_errors(baseline, gaps, tracked, [self.TREE], ["tests"], pins)

    def test_a_drop_the_hub_also_deleted_needs_a_row(self) -> None:
        self.assertEqual(
            self.errors({"KEPT.md"}, {}),
            [
                "files.json: 'GONE.md' was a carried file, and the manifest dropped it while the audit sees no hub file there, so it reports no downstream copy. Add a fleet-wide spec/divergences.json 'gaps' row, one with no repos. Use 'retire' to delete the copies, or 'accepted' to leave them, as for a file moved into a tree"
            ],
        )

    def test_a_row_or_a_hub_copy_settles_the_drop(self) -> None:
        """The hub still tracking HOSTED.md makes it hub-only, which the audit reports without a row."""
        for kind in ("retire", "accepted"):
            with self.subTest(kind=kind):
                self.assertEqual(self.errors({"KEPT.md"}, {"GONE.md": kind}), [])

    def test_a_row_the_audit_does_not_act_on_leaves_the_drop_unsettled(self) -> None:
        """An investigate row neither has the audit report the copies nor decides to leave them."""
        self.assertEqual(
            [e.split(". ", 1)[1] for e in self.errors({"KEPT.md"}, {"GONE.md": "investigate"})],
            [
                "Change its 'investigate' gaps row. Use 'retire' to delete the copies, or 'accepted' to leave them, as for a file moved into a tree"
            ],
        )

    def test_a_file_moved_into_a_tree_owes_an_accepted_row(self) -> None:
        """lib/fleet/moved.sh left the baseline for a tree's target, so the decision is recorded rather than assumed."""
        pins = self.PINS | {"lib/fleet/moved.sh"}
        got = self.errors({"KEPT.md"}, {"GONE.md": "retire"}, pins)
        self.assertEqual([e.split("'")[1] for e in got], ["lib/fleet/moved.sh"])
        moved = {"GONE.md": "retire", "lib/fleet/moved.sh": "accepted"}
        self.assertEqual(self.errors({"KEPT.md"}, moved, pins), [])

    def test_a_tracked_path_the_audit_skips_is_still_a_drop(self) -> None:
        """A tree source or a repo-owned tree keeps a hub path out of the audit's hub-only set."""
        got = self.errors(set(), {}, pins=frozenset({"src/SHADOW.md", "tests/OWNED.md"}))
        self.assertEqual([e.split("'")[1] for e in got], ["src/SHADOW.md", "tests/OWNED.md"])

    def test_an_unpinned_baseline_path_is_reported(self) -> None:
        self.assertEqual(
            self.errors({"KEPT.md", "GONE.md", "NEW.md"}, {}),
            [
                "files.json: baseline path 'NEW.md' has no line in spec/validate.py CARRIED_PATH_PINS, so a later drop of it goes unseen"
            ],
        )

    def test_the_shipped_manifest_and_ledger_are_clean(self) -> None:
        entries: list[dict[str, Any]] = validate.load("spec/files.json")["baseline"]
        baseline = {e["path"] for e in entries}
        _, fleet = validate.gap_scope_errors(
            validate.load("spec/divergences.json")["gaps"], set(), set()
        )
        tracked = validate.hub_tracked_paths(validate.ROOT)
        self.assertIsNotNone(tracked)
        assert tracked is not None
        files: dict[str, Any] = validate.load("spec/files.json")
        owned = [o["source"] for o in files["repoOwnedTrees"]]
        self.assertEqual(
            validate.dropped_carry_errors(baseline, fleet, tracked, files["trees"], owned), []
        )


class DropRemedyForTreePathCase(unittest.TestCase):
    """A path moved into a tree is steered to accepted, and every other path keeps the old text."""

    TREE: ClassVar[dict[str, Any]] = DroppedCarryCase.TREE

    def test_a_target_path_names_accepted_only(self) -> None:
        got = validate.dropped_carry_errors(
            set(), {}, set(), [self.TREE], [], {"lib/fleet/moved.sh"}
        )
        self.assertEqual(len(got), 1)
        self.assertIn("Use 'accepted'", got[0])
        self.assertNotIn("Use 'retire'", got[0])
        self.assertIn("a file the tree's check requires", got[0])

    def test_a_tracked_source_path_names_accepted_with_its_own_reason(self) -> None:
        got = validate.dropped_carry_errors(
            set(), {}, {"src/moved.sh"}, [self.TREE], [], {"src/moved.sh"}
        )
        self.assertEqual(len(got), 1)
        self.assertIn("Use 'accepted'", got[0])
        self.assertNotIn("Use 'retire'", got[0])
        self.assertIn("the tree source 'src'", got[0])
        self.assertIn("without comparing the copy to past hub versions", got[0])
        self.assertNotIn("a file the tree's check requires", got[0])

    def test_an_untracked_source_path_keeps_the_retire_choice(self) -> None:
        # The audit compares an untracked retired path with past hub versions, so retire is valid there.
        got = validate.dropped_carry_errors(set(), {}, set(), [self.TREE], [], {"src/moved.sh"})
        self.assertEqual(len(got), 1)
        self.assertIn("Use 'retire' to delete the copies, or 'accepted'", got[0])
        self.assertNotIn("the tree source", got[0])

    def test_another_path_keeps_the_retire_choice(self) -> None:
        got = validate.dropped_carry_errors(set(), {}, set(), [self.TREE], [], {"GONE.md"})
        self.assertIn("Use 'retire' to delete the copies, or 'accepted'", got[0])


class DroppedTreeCase(unittest.TestCase):
    """A tree target the manifest drops owes an accepted fleet-wide row, since the audit reads no directory copy."""

    PINS = frozenset({"lib/kept", "lib/gone"})

    def errors(self, targets: list[str], fleet: Mapping[str, object]) -> list[str]:
        return validate.dropped_tree_errors(targets, fleet, self.PINS)

    def test_a_declared_target_with_no_pin_errors(self) -> None:
        got = self.errors(["lib/kept", "lib/gone", "lib/new"], {})
        self.assertEqual(len(got), 1)
        self.assertIn("'lib/new' has no line in spec/validate.py CARRIED_TREE_PINS", got[0])

    def test_a_dropped_target_with_no_row_errors(self) -> None:
        got = self.errors(["lib/kept"], {})
        self.assertEqual(len(got), 1)
        self.assertIn("'lib/gone'", got[0])
        self.assertIn("downstream copies are now unreported", got[0])
        self.assertIn("'accepted'", got[0])

    def test_a_dropped_target_with_a_retire_row_is_refused(self) -> None:
        got = self.errors(["lib/kept"], {"lib/gone": "retire"})
        self.assertEqual(len(got), 1)
        self.assertIn("'retire' is refused for a tree target", got[0])
        self.assertIn("would delete nothing", got[0])

    def test_a_dropped_target_with_another_disposition_must_be_accepted(self) -> None:
        got = self.errors(["lib/kept"], {"lib/gone": "track"})
        self.assertEqual(len(got), 1)
        self.assertIn("must be 'accepted', not 'track'", got[0])

    def test_a_dropped_target_with_an_accepted_row_passes(self) -> None:
        self.assertEqual(self.errors(["lib/kept"], {"lib/gone": "accepted"}), [])

    def test_a_directory_row_passes_the_existing_gap_checks(self) -> None:
        """An accepted fleet-wide row at a path no file holds trips neither the scope check nor the retired-path check."""
        gaps = [
            {
                "path": "lib/gone",
                "disposition": "accepted",
                "reason": "left in place",
                "tracking": None,
            }
        ]
        scope, fleet = validate.gap_scope_errors(gaps, set(), set())
        self.assertEqual(scope, [])
        self.assertEqual(fleet, {"lib/gone": "accepted"})
        self.assertEqual(validate.retired_path_errors(gaps, fleet, set(), {"a.md"}, [], []), [])
        self.assertEqual(self.errors(["lib/kept"], fleet), [])

    def test_the_shipped_manifest_and_ledger_are_clean(self) -> None:
        trees: list[dict[str, Any]] = validate.load("spec/files.json")["trees"]
        targets = [t["target"] for t in trees]
        _, fleet = validate.gap_scope_errors(
            validate.load("spec/divergences.json")["gaps"], set(), set()
        )
        self.assertEqual(validate.dropped_tree_errors(targets, fleet), [])
        self.assertLessEqual(set(targets), validate.CARRIED_TREE_PINS)

    def test_the_gate_reaches_the_check(self) -> None:
        marker = "fixture dropped_tree_errors error"
        out = io.StringIO()
        with (
            unittest.mock.patch.object(validate, "dropped_tree_errors", return_value=[marker]),
            contextlib.redirect_stdout(out),
        ):
            status = validate.main([])
        self.assertEqual(status, 1)
        self.assertIn(marker, out.getvalue())


class RetiredPathCase(unittest.TestCase):
    """A retire row a tree or a repo-owned tree governs is refused, and a scoped row needs a path the audit reports."""

    TREE: ClassVar[dict[str, Any]] = DroppedCarryCase.TREE

    def errors(
        self,
        gaps: list[dict[str, Any]],
        tracked: set[str] | None = None,
        baseline: set[str] | None = None,
    ) -> list[str]:
        fleet = {g["path"]: g["disposition"] for g in gaps if "repos" not in g}
        return validate.retired_path_errors(
            gaps,
            fleet,
            baseline or set(),
            tracked or set(),
            [self.TREE],
            ["tests"],
        )

    @staticmethod
    def row(path: str, disposition: str = "retire", **extra: Any) -> dict[str, Any]:
        return {"path": path, "disposition": disposition, "reason": "r", **extra}

    def test_a_retire_row_on_a_tree_target_is_refused(self) -> None:
        got = self.errors([self.row("lib/fleet/a.sh")])
        self.assertEqual(len(got), 1)
        self.assertIn("Use 'accepted'", got[0])
        self.assertIn("a tree carries the path", got[0])
        self.assertIn("a file the tree's check requires", got[0])

    def test_a_retire_row_on_a_tracked_source_path_is_refused_with_its_own_reason(self) -> None:
        got = self.errors([self.row("src/a.sh")], tracked={"src/a.sh"})
        self.assertEqual(len(got), 1)
        self.assertIn("Use 'accepted'", got[0])
        self.assertIn("the tree source 'src'", got[0])
        self.assertIn("without comparing the copy to past hub versions", got[0])
        self.assertNotIn("a file the tree's check requires", got[0])
        self.assertNotIn("a tree carries the path", got[0])

    def test_a_retire_row_on_an_untracked_source_path_is_clean(self) -> None:
        # The audit compares an untracked retired path with past hub versions, so nothing refuses the row.
        self.assertEqual(self.errors([self.row("src/a.sh")]), [])

    def test_an_accepted_row_under_a_tree_is_clean(self) -> None:
        self.assertEqual(self.errors([self.row("lib/fleet/a.sh", "accepted")]), [])

    def test_a_retire_row_under_a_repo_owned_tree_is_refused(self) -> None:
        got = self.errors([self.row("tests/a.py")])
        self.assertEqual(len(got), 1)
        self.assertIn("the repositories' own", got[0])
        self.assertIn("Drop the row", got[0])

    def test_a_plain_retire_row_is_clean(self) -> None:
        self.assertEqual(self.errors([self.row("GONE.md")]), [])

    def test_a_scoped_row_needs_a_retire_row_or_a_hub_file(self) -> None:
        scoped = self.row("GONE.md", "accepted", repos=["A"])
        self.assertEqual(len(self.errors([scoped])), 1)
        self.assertEqual(self.errors([self.row("GONE.md"), scoped]), [])
        self.assertEqual(self.errors([scoped], tracked={"GONE.md"}), [])

    def test_a_hub_file_the_audit_does_not_see_is_no_candidate(self) -> None:
        """A baseline path, a tree source and a repo-owned path never reach the audit's hub-only set."""
        for path, kwargs in (
            ("KEPT.md", {"baseline": {"KEPT.md"}}),
            ("src/a.sh", {}),
            ("tests/a.py", {}),
        ):
            with self.subTest(path=path):
                scoped = self.row(path, "accepted", repos=["A"])
                self.assertEqual(len(self.errors([scoped], tracked={path}, **kwargs)), 1)

    def test_the_gate_reaches_the_check(self) -> None:
        marker = "fixture retired_path_errors error"
        out = io.StringIO()
        with (
            unittest.mock.patch.object(validate, "retired_path_errors", return_value=[marker]),
            contextlib.redirect_stdout(out),
        ):
            status = validate.main([])
        self.assertEqual(status, 1)
        self.assertIn(marker, out.getvalue())


class HubTrackedPathsCase(unittest.TestCase):
    """The drop check reads regular files, as the audit does, and reports a tree git cannot list."""

    def test_only_regular_files_are_listed(self) -> None:
        listing = (
            b"100644 " + b"0" * 40 + b" 0\tREADME.md\0"
            b"100755 " + b"0" * 40 + b" 0\trun.sh\0"
            b"120000 " + b"0" * 40 + b" 0\tlink.md\0"
            b"160000 " + b"0" * 40 + b" 0\tsub\0"
        )
        done = subprocess.CompletedProcess([], 0, stdout=listing, stderr=b"")
        with unittest.mock.patch.object(subprocess, "run", return_value=done):
            self.assertEqual(validate.hub_tracked_paths(validate.ROOT), {"README.md", "run.sh"})

    def test_a_path_that_is_not_utf8_is_listed_rather_than_raising(self) -> None:
        """The audit decodes the hub's tracked paths with surrogateescape, so the gate does too."""
        listing = b"100644 " + b"0" * 40 + b" 0\tbad-\xff.md\0"
        done = subprocess.CompletedProcess([], 0, stdout=listing, stderr=b"")
        with unittest.mock.patch.object(subprocess, "run", return_value=done):
            self.assertEqual(validate.hub_tracked_paths(validate.ROOT), {"bad-\udcff.md"})

    def test_a_tree_git_cannot_list_is_reported_rather_than_checked(self) -> None:
        out = io.StringIO()
        with (
            unittest.mock.patch.object(validate, "hub_tracked_paths", return_value=None),
            contextlib.redirect_stdout(out),
        ):
            status = validate.main([])
        self.assertEqual(status, 1)
        self.assertIn("could not list the hub's tracked files with git ls-files", out.getvalue())


class DroppedCarryWithoutLedgerCase(unittest.TestCase):
    """The drop check runs with no ledger present, since a missing ledger settles no drop."""

    def test_the_drop_check_runs_where_the_ledger_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shutil.copytree(validate.ROOT / "spec", root / "spec")
            copy_host_gate(root)
            (root / "registry").mkdir()
            shutil.copy(
                validate.ROOT / "registry" / "repos.schema.json",
                root / "registry" / "repos.schema.json",
            )
            (root / "registry" / "repos.json").write_text(
                json.dumps(
                    {
                        "defaults": {"groundTruthBranch": "main"},
                        "repos": [
                            {
                                "name": "Fixture",
                                "url": "https://github.com/owner/fixture",
                                "status": "backlog",
                                "classificationPending": True,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (root / "spec" / "divergences.json").unlink()
            env = without_git_location()
            subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, timeout=60, env=env)
            subprocess.run(["git", "-C", str(root), "add", "spec"], check=True, timeout=60, env=env)
            result = subprocess.run(
                [sys.executable, str(root / "spec" / "validate.py")],
                env={**env, "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
        output = result.stdout + result.stderr
        self.assertNotIn("Traceback", output)
        self.assertNotIn("could not list the hub's tracked files with git ls-files", output)
        self.assertIn("was a carried file, and the manifest dropped it", output)


class GapScopeCase(unittest.TestCase):
    """A gaps row scoped by repos is one repository's keep decision, and a path holds one fleet-wide row."""

    def test_a_scoped_keep_beside_a_fleet_row_is_clean(self) -> None:
        gaps = [
            {"path": "CLAUDE.md", "disposition": "retire", "reason": "r"},
            {"path": "CLAUDE.md", "disposition": "accepted", "reason": "r", "repos": ["A"]},
        ]
        self.assertEqual(
            validate.gap_scope_errors(gaps, {"A"}, {"A"}), ([], {"CLAUDE.md": "retire"})
        )

    def test_each_scoping_defect_is_reported(self) -> None:
        gaps = [
            {"path": "a.md", "disposition": "retire", "reason": "r"},
            {"path": "a.md", "disposition": "accepted", "reason": "r"},
            {"path": "b.md", "disposition": "retire", "reason": "r", "repos": ["A"]},
            {"path": "c.md", "disposition": "accepted", "reason": "r", "repos": ["Nobody"]},
            {"path": "d.md", "disposition": "accepted", "reason": "r", "repos": []},
            {"path": "e.md", "disposition": "accepted", "reason": "r", "repos": ["Archived"]},
        ]
        errors, fleet = validate.gap_scope_errors(gaps, {"A", "Archived"}, {"A"})
        self.assertEqual(
            errors,
            [
                "divergences.json: gap 'a.md' has more than one fleet-wide row",
                "divergences.json: gap 'b.md' is scoped by repos, so its disposition must be 'accepted', a keep decision for those repos alone",
                "divergences.json: gap 'c.md' repo 'Nobody' not in the registry",
                "divergences.json: gap 'd.md' repos must be a non-empty array of strings",
                "divergences.json: gap 'e.md' repo 'Archived' is not cataloged, so no audit reads its copy",
            ],
        )
        self.assertEqual(fleet, {"a.md": "retire"})

    def test_the_gate_reaches_both_checks(self) -> None:
        """Deleting either call site leaves every helper test above green, so run the gate's own entry point."""
        for name in ("gap_scope_errors", "dropped_carry_errors"):
            with self.subTest(check=name):
                marker = f"fixture {name} error"
                value: object = ([marker], {}) if name == "gap_scope_errors" else [marker]
                out = io.StringIO()
                with (
                    unittest.mock.patch.object(validate, name, return_value=value),
                    contextlib.redirect_stdout(out),
                ):
                    status = validate.main([])
                self.assertEqual(status, 1)
                self.assertIn(marker, out.getvalue())


class InvestigateTrackingWiringCase(unittest.TestCase):
    """The helper is wired into both ledger loops, which no test of the helper alone can show.

    Deleting either call site, or handing the `dispositions` loop the `gap` label, leaves every helper
    test green. It leaves `spec/validate.py` green too whenever the live ledger is compliant.
    So this runs the real script against a scratch tree whose ledger defers in both arrays.
    """

    MESSAGE = "disposition 'investigate' requires a non-empty tracking value"

    def run_against(self, tracking: object) -> str:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shutil.copytree(validate.ROOT / "spec", root / "spec")
            copy_host_gate(root)
            (root / "registry").mkdir()
            # The gate reads the schema's own property names to check for an unknown key, so the scratch tree carries it.
            shutil.copy(
                validate.ROOT / "registry" / "repos.schema.json",
                root / "registry" / "repos.schema.json",
            )
            (root / "registry" / "repos.json").write_text(
                json.dumps(
                    {
                        "defaults": {"groundTruthBranch": "main"},
                        "repos": [
                            {
                                "name": "Fixture",
                                "url": "https://github.com/owner/fixture",
                                "status": "backlog",
                                "classificationPending": True,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            # One marker per array, each carrying a defect its loop always reports whatever the tracking value is.
            # Keying the proof on the entries under test would leave the absence assertion below passing on a run that never reached them.
            (root / "spec" / "divergences.json").write_text(
                json.dumps(
                    {
                        "dispositions": [
                            {
                                "path": "AGENTS.md",
                                "repos": ["Fixture"],
                                "disposition": "investigate",
                                "reason": "Deferred in the dispositions array.",
                                "tracking": tracking,
                            },
                            {
                                "path": "WORKFLOW.md",
                                "repos": ["Fixture"],
                                "disposition": "retire",
                                "reason": "",
                                "tracking": None,
                            },
                        ],
                        "gaps": [
                            {
                                "path": "fixture/deferred-here.txt",
                                "disposition": "investigate",
                                "reason": "Deferred in the gaps array.",
                                "tracking": tracking,
                            },
                            {
                                "path": "fixture/marker.txt",
                                "disposition": "retire",
                                "reason": "",
                                "tracking": None,
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, str(root / "spec" / "validate.py")],
                env={**without_git_location(), "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertNotIn("Traceback", output)
            for marker in (
                "divergences.json: 'WORKFLOW.md' reason must be a non-empty string",
                "divergences.json: gap 'fixture/marker.txt' reason must be a non-empty string",
            ):
                self.assertIn(
                    marker,
                    output,
                    "a ledger loop was never reached, so an absence assertion would be vacuous",
                )
            return output

    def test_both_arrays_refuse_an_untracked_investigate_entry(self) -> None:
        output = self.run_against(None)
        self.assertIn(f"divergences.json: 'AGENTS.md' {self.MESSAGE}", output)
        self.assertIn(f"divergences.json: gap 'fixture/deferred-here.txt' {self.MESSAGE}", output)

    def test_a_tracked_investigate_entry_passes_both_arrays(self) -> None:
        self.assertNotIn(self.MESSAGE, self.run_against("owner/repo#123"))

    def test_the_gate_subprocess_does_not_inherit_a_git_location(self) -> None:
        # An inherited GIT_DIR points the scratch tree's git ls-files at the caller's repository, so the run would not measure the scratch tree.
        real_run = subprocess.run
        seen: list[dict[str, str] | None] = []

        def recording_run(*args: Any, **kwargs: Any) -> Any:
            if any("validate.py" in str(a) for a in args[0]):
                seen.append(kwargs.get("env"))
            return real_run(*args, **kwargs)

        with (
            unittest.mock.patch.dict(os.environ, {"GIT_DIR": str(validate.ROOT / ".git")}),
            unittest.mock.patch.object(subprocess, "run", recording_run),
        ):
            self.run_against("owner/repo#123")
        self.assertEqual(len(seen), 1)
        self.assertIsNotNone(seen[0])
        self.assertNotIn("GIT_DIR", seen[0] or {})


class InvestigateTrackingSchemaMirrorCase(unittest.TestCase):
    """spec/divergences.schema.json is advisory, since CI runs no JSON-schema validation, so it answers to spec/validate.py.

    The conditional has to stay present for both arrays. This is because a schema that stops asserting the rule leaves
    an editor green on exactly the entry the gate refuses. The two are deliberately unequal, and in one
    direction only:
    - the schema refuses an absent, null, empty, or non-string value
    - the gate refuses every one of those plus a value that is only whitespace

    A schema pattern closing that last gap would refuse a value the gate accepts.
    That is the direction an earlier attempt was reverted for on the registry schema.
    The reason here is the same one.
    U+FEFF is an ECMA-262 `\\s` character and `str.strip` does not remove it, so a `\\S` pattern would
    refuse a value this gate keeps.
    """

    def setUp(self) -> None:
        self.schema: dict[str, Any] = json.loads(
            (validate.ROOT / "spec" / "divergences.schema.json").read_text(encoding="utf-8")
        )

    def test_both_arrays_carry_the_conditional(self) -> None:
        for array in ("dispositions", "gaps"):
            with self.subTest(array=array):
                self.assertIn(
                    {"$ref": "#/$defs/investigateNeedsTracking"},
                    self.schema["properties"][array]["items"]["allOf"],
                )

    def test_a_scoped_gap_row_is_held_to_accepted(self) -> None:
        """The gate refuses a scoped row that does not accept, so the schema asserts it for an editor too."""
        self.assertIn(
            {"$ref": "#/$defs/scopedGapAccepts"},
            self.schema["properties"]["gaps"]["items"]["allOf"],
        )
        rule = self.schema["$defs"]["scopedGapAccepts"]
        self.assertEqual(rule["if"]["required"], ["repos"])
        self.assertEqual(rule["then"]["properties"]["disposition"]["const"], "accepted")

    def test_the_conditional_requires_a_non_empty_tracking_value(self) -> None:
        rule = self.schema["$defs"]["investigateNeedsTracking"]
        self.assertEqual(rule["if"]["properties"]["disposition"]["const"], "investigate")
        self.assertEqual(rule["then"]["required"], ["tracking"])
        self.assertEqual(rule["then"]["properties"]["tracking"]["type"], "string")
        self.assertEqual(rule["then"]["properties"]["tracking"]["minLength"], 1)

    def test_the_gate_is_the_stricter_of_the_two(self) -> None:
        """A whitespace-only value satisfies minLength and is refused by the gate, which is the safe direction."""
        self.assertEqual(
            len(
                validate.investigate_tracking_errors(
                    "gap 'x'", {"disposition": "investigate", "tracking": " "}
                )
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
