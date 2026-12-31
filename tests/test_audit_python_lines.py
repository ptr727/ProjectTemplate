#!/usr/bin/env python3
"""spec/audit_python_lines.py over constructed caller stubs, and its registration in spec/audit.py."""

from __future__ import annotations

import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_python_lines

PUBLISHER = ".github/workflows/publish-release.yml"
HUB_SLUG = "o/h"
HUB = f"{HUB_SLUG}/.github/workflows"
HELPERS = (audit.job_nodes, audit.job_hub_tasks, audit._mapping, audit._plain, audit._scalar_text)


def stub(
    validate_lines: str | None, build_lines: str | None, pypi: str | None = None, matrix: str = ""
) -> str:
    """A caller whose validate job and publish job pass the given python-versions values."""

    def inputs(lines: str | None, extra: str = "") -> str:
        body = extra + (f"      python-versions: '{lines}'\n" if lines is not None else "")
        return f"    with:\n{body}" if body else ""

    pypi_line = f"      enable_pypi: {pypi}\n" if pypi is not None else ""
    return (
        "on:\n  push:\njobs:\n"
        f"  validate:\n    uses: {HUB}/validate-task.yml@x\n{inputs(validate_lines, matrix)}"
        f"  publish:\n    needs: [validate]\n    uses: {HUB}/build-release-task.yml@x\n"
        f"{inputs(build_lines, pypi_line)}"
    )


def drift(text: str, root: str | None = "3.13", is_hub: bool = False) -> list[tuple[str, str]]:
    return audit_python_lines.findings(PUBLISHER, text, root, HELPERS, HUB_SLUG, is_hub)


class FindingsCase(unittest.TestCase):
    """Which validate and build pairs the check reports."""

    def test_equal_values_match(self) -> None:
        self.assertEqual(drift(stub('["3.13", "3.14"]', '["3.13", "3.14"]')), [])

    def test_order_and_spacing_do_not_matter(self) -> None:
        self.assertEqual(drift(stub('["3.13","3.14"]', '[" 3.14", "3.13"]')), [])

    def test_two_empty_values_match(self) -> None:
        self.assertEqual(drift(stub(None, None)), [])
        self.assertEqual(drift(stub(None, None), root=None), [])

    def test_empty_matches_the_root_line_alone(self) -> None:
        self.assertEqual(drift(stub('["3.13"]', None)), [])
        self.assertEqual(drift(stub(None, '["3.13"]')), [])

    def test_extra_tested_line_with_an_empty_release_input_drifts(self) -> None:
        [(kind, message)] = drift(stub('["3.13", "3.14"]', None))
        self.assertEqual(kind, "DRIFT")
        self.assertIn("job publish consumes the package under ['3.13']", message)
        self.assertIn("job validate tests under ['3.13', '3.14']", message)

    def test_differing_lists_drift(self) -> None:
        self.assertEqual(len(drift(stub('["3.13", "3.14"]', '["3.13", "3.12"]'))), 1)

    def test_pypi_off_is_out_of_scope(self) -> None:
        self.assertEqual(drift(stub('["3.13", "3.14"]', None, pypi="false")), [])

    def test_pypi_left_on_or_set_by_expression_is_compared(self) -> None:
        self.assertEqual(len(drift(stub('["3.13", "3.14"]', None, pypi="true"))), 1)
        expression = "${{ inputs.pypi }}"
        self.assertEqual(len(drift(stub('["3.13", "3.14"]', None, pypi=expression))), 1)

    def test_an_expression_compares_by_its_text(self) -> None:
        same = "${{ vars.PYTHON_LINES }}"
        self.assertEqual(drift(stub(same, same)), [])
        self.assertEqual(len(drift(stub(same, None))), 1)

    def test_a_yaml_sequence_is_not_read_as_lines(self) -> None:
        text = stub(None, '["3.13"]').replace(
            "      python-versions: '[\"3.13\"]'\n", '      python-versions: ["3.13"]\n'
        )
        [(_, message)] = drift(text)
        self.assertIn(repr(audit_python_lines.STRUCTURED), message)

    def test_other_paths_and_unparsed_text_report_nothing(self) -> None:
        text = stub('["3.13", "3.14"]', None)
        self.assertEqual(
            audit_python_lines.findings(
                ".github/workflows/x.yml", text, "3.13", HELPERS, HUB_SLUG, False
            ),
            [],
        )
        self.assertEqual(drift("jobs: [unclosed\n"), [])
        self.assertEqual(drift("jobs: {}\n"), [])

    def test_a_matrix_caller_is_compared_on_its_python_versions(self) -> None:
        legs = '      test-matrix: \'[{"label": "a", "python-version": "3.14"}]\'\n'
        self.assertEqual(drift(stub('["3.13"]', '["3.13"]', matrix=legs)), [])
        self.assertEqual(len(drift(stub('["3.13", "3.14"]', None, matrix=legs))), 1)

    def test_only_a_call_reaching_the_hub_task_is_read(self) -> None:
        text = stub('["3.13", "3.14"]', None)
        local, other = "./.github/workflows", "other/h/.github/workflows"
        self.assertEqual(len(drift(text)), 1, "the hub's own copy is read downstream")
        cases = [
            (
                "a local validate copy downstream",
                text.replace(f"{HUB}/validate-task", f"{local}/validate-task"),
            ),
            (
                "a local build copy downstream",
                text.replace(f"{HUB}/build-release", f"{local}/build-release"),
            ),
            (
                "another owner's validate copy",
                text.replace(f"{HUB}/validate-task", f"{other}/validate-task"),
            ),
            (
                "another owner's build copy",
                text.replace(f"{HUB}/build-release", f"{other}/build-release"),
            ),
        ]
        for label, case in cases:
            with self.subTest(label):
                self.assertEqual(drift(case), [])
        self.assertEqual(
            len(drift(text.replace(HUB, local), is_hub=True)), 1, "the hub's own local call"
        )

    def test_root_line_skips_comments_and_blanks(self) -> None:
        self.assertEqual(audit_python_lines.root_line("# pin\n\n 3.14 \n3.13\n"), "3.14")
        self.assertIsNone(audit_python_lines.root_line(None))


class CheckCase(unittest.TestCase):
    """The registered check's gate on fidelity, the build-pypi hook, and the root .python-version."""

    def run_for(self, tree: set[str], fidelity: str = "interface") -> SimpleNamespace:
        reads: list[str] = []

        def read_text(path: str) -> str:
            reads.append(path)
            return "3.13\n"

        return SimpleNamespace(
            slug="o/caller",
            hub=False,
            baseline={PUBLISHER: ({"fidelity": fidelity}, set(), set())},
            content={PUBLISHER: stub('["3.13", "3.14"]', None)},
            tree=tree,
            read_text=read_text,
            reads=reads,
        )

    def check(self, run: SimpleNamespace, path: str) -> list[tuple[str, str]]:
        """The registered check, its helpers bound from spec/audit.py as audit_repo binds them, under the hub `HUB_SLUG`."""
        check = audit.check_function(audit.registered_check("interface.python-versions"))
        with mock.patch.object(audit, "hub_repo_name", lambda: HUB_SLUG.split("/")[1]):
            return check(run, path)

    def test_default_leaf_caller_is_checked_against_its_root_line(self) -> None:
        run = self.run_for({PUBLISHER, ".python-version"})
        self.assertEqual(len(self.check(run, PUBLISHER)), 1)
        self.assertEqual(run.reads, [".python-version"])

    def test_another_interface_file_reads_nothing(self) -> None:
        run = self.run_for({PUBLISHER, ".python-version"})
        other = ".github/workflows/merge-bot-pull-request.yml"
        run.baseline[other] = run.baseline[PUBLISHER]
        run.content[other] = run.content[PUBLISHER]
        self.assertEqual(self.check(run, other), [])
        self.assertEqual(run.reads, [])

    def test_a_local_call_is_read_only_in_the_hub(self) -> None:
        for is_hub, expected in ((False, 0), (True, 1)):
            with self.subTest(is_hub=is_hub):
                run = self.run_for({PUBLISHER, ".python-version"})
                run.content[PUBLISHER] = run.content[PUBLISHER].replace(HUB, "./.github/workflows")
                run.hub = is_hub
                self.assertEqual(len(self.check(run, PUBLISHER)), expected)

    def test_own_build_pypi_hook_is_out_of_scope(self) -> None:
        run = self.run_for({PUBLISHER, ".python-version", audit_python_lines.HOOK})
        self.assertEqual(self.check(run, PUBLISHER), [])

    def test_unread_tree_or_other_fidelity_reports_nothing(self) -> None:
        run = self.run_for(set())
        run.tree = None
        self.assertEqual(self.check(run, PUBLISHER), [])
        self.assertEqual(
            self.check(self.run_for({PUBLISHER}, "presence"), PUBLISHER),
            [],
        )

    def test_audit_registers_the_check(self) -> None:
        [check] = [c for c in audit.registered_checks() if c["id"] == "interface.python-versions"]
        self.assertIs(audit.check_function(check).func, audit_python_lines.check)


if __name__ == "__main__":
    unittest.main()
