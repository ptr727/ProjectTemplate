#!/usr/bin/env python3
"""spec/audit_pyconfig.py's checks and exclusion read over constructed trees, called as spec/checks.json registers them."""

from __future__ import annotations

import pathlib
import sys
import unittest
from collections.abc import Mapping
from typing import Any

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_pyconfig

HELPER = "hub_fetch_run.py"
CONFORMANT = 'extend-exclude = ["./hub_fetch_run.py"]\nforce-exclude = true\n'
PINNED = '[tool.mypy]\nplatform = "linux"\n\n[tool.pyright]\npythonPlatform = "Linux"\n'


def run_of(files: Mapping[str, str | None], entry: dict[str, Any] | None = None) -> audit.Run:
    """A downstream run whose tree tracks exactly FILES, each read as its text, None reading as unreadable."""
    run = audit.Run(entry or {"name": "Widget"}, {}, "o/r", "main", {}, None, None)
    run.__dict__["entries"] = dict.fromkeys(files, "0" * 40)
    run.__dict__["read_text"] = files.get
    return run


def check(cid: str, run: Any) -> list[tuple[str, str]]:
    return audit.check_function(audit.registered_check(cid))(run)


def ruff(files: Mapping[str, str | None]) -> list[str]:
    return [text for _, text in check("ruff.hook-helper", run_of({HELPER: "", **files}))]


def platform(files: Mapping[str, str | None], **entry: Any) -> list[str]:
    run = run_of(files, {"name": "Widget", **entry})
    return [text for _, text in check(audit_pyconfig.PLATFORM_ID, run)]


class RuffHelperExclusionCase(unittest.TestCase):
    def assert_one(self, findings: list[str], *parts: str) -> None:
        self.assertEqual(len(findings), 1, findings)
        for part in parts:
            self.assertIn(part, findings[0])

    def test_a_conformant_root_config_passes_in_each_file_ruff_reads(self) -> None:
        for name, text in (
            ("pyproject.toml", f"[tool.ruff]\n{CONFORMANT}"),
            ("ruff.toml", CONFORMANT),
            (".ruff.toml", CONFORMANT),
        ):
            with self.subTest(name):
                self.assertEqual(ruff({name: text}), [])

    def test_a_repo_with_no_root_ruff_config_passes(self) -> None:
        cases: list[tuple[str, dict[str, str | None]]] = [
            ("no config at all", {}),
            ("a pyproject.toml with no [tool.ruff]", {"pyproject.toml": "[tool.mypy]\n"}),
            ("a nested ruff.toml only", {"tools/ruff.toml": "line-length = 1\n"}),
        ]
        for label, files in cases:
            with self.subTest(label):
                self.assertEqual(ruff(files), [])

    def test_a_repo_not_carrying_the_root_helper_is_not_judged(self) -> None:
        for files in ({"ruff.toml": "x = ["}, {"tools/hub_fetch_run.py": "", "ruff.toml": ""}):
            with self.subTest(files=files):
                run = run_of(files)
                self.assertEqual(check("ruff.hook-helper", run), [])

    def test_an_unread_tree_reports_nothing(self) -> None:
        run = audit.Run({"name": "Widget"}, {}, "o/r", "main", {}, None, None)
        run.__dict__["entries"] = None
        self.assertEqual(check("ruff.hook-helper", run), [])

    def test_only_the_config_ruff_reads_is_judged(self) -> None:
        bare = "line-length = 100\n"
        self.assertEqual(ruff({".ruff.toml": CONFORMANT, "pyproject.toml": "[tool.ruff]\n"}), [])
        self.assertEqual(ruff({"ruff.toml": CONFORMANT, "pyproject.toml": "[tool.ruff]\n"}), [])
        self.assertEqual(ruff({".ruff.toml": CONFORMANT, "ruff.toml": bare}), [])
        findings = ruff({".ruff.toml": bare, "ruff.toml": CONFORMANT})
        self.assertEqual(len(findings), 2, findings)
        self.assertTrue(all(f.startswith("ruff: .ruff.toml ") for f in findings), findings)

    def test_an_unanchored_entry_is_reported_as_unanchored(self) -> None:
        for entry in ("hub_fetch_run.py", "**/hub_fetch_run.py"):
            with self.subTest(entry):
                text = f'extend-exclude = ["{entry}"]\nforce-exclude = true\n'
                self.assert_one(ruff({"ruff.toml": text}), f"lists '{entry}'", "unanchored")

    def test_an_unanchored_entry_beside_the_anchored_one_is_still_reported(self) -> None:
        for key in ("extend-exclude", "exclude"):
            with self.subTest(key):
                text = CONFORMANT + f'{key} = ["hub_fetch_run.py"]\n'
                if key == "extend-exclude":
                    text = 'extend-exclude = ["./hub_fetch_run.py", "hub_fetch_run.py"]\n'
                    text += "force-exclude = true\n"
                self.assert_one(ruff({"ruff.toml": text}), f"{key} lists 'hub_fetch_run.py'")

    def test_an_extending_config_hands_only_what_it_leaves_unsettled_to_the_reader(self) -> None:
        inherited = "that no inherited entry names hub_fetch_run.py unanchored"
        listed = "that a config in the repository root lists './hub_fetch_run.py' in extend-exclude"
        show = "ruff check --show-settings {}, run from the repository root, prints each entry"
        placed = "'./hub_fetch_run.py' must sit under file_resolver.extend_exclude, not file_resolver.exclude"
        effect = "ruff check hub_fetch_run.py, run from the repository root, reports no Python files found"
        force = "that the resolved force-exclude is true"
        findings = ruff({"ruff.toml": 'extend = "./pyproject.toml"\n'})
        self.assert_one(
            findings, "ruff: ruff.toml extends './pyproject.toml'", show.format("ruff.toml"), effect
        )
        self.assertIn(f"{listed}, {inherited}, and {force}. Check by hand", findings[0])
        self.assertIn(placed, findings[0])
        findings = ruff({"pyproject.toml": f'[tool.ruff]\nextend = "base.toml"\n{CONFORMANT}'})
        self.assert_one(findings, "ruff: pyproject.toml [tool.ruff] extends 'base.toml'")
        self.assertIn(f"cannot check {inherited}. Check by hand", findings[0])
        self.assertIn(show.format("pyproject.toml"), findings[0])
        self.assertNotIn(effect, findings[0])
        self.assertNotIn(placed, findings[0])

    def test_an_extending_config_is_still_held_to_what_it_settles_itself(self) -> None:
        bare = 'extend = "base.toml"\nextend-exclude = ["hub_fetch_run.py"]\nforce-exclude = true\n'
        findings = ruff({"ruff.toml": bare})
        self.assertEqual(len(findings), 2, findings)
        self.assertIn("extend-exclude lists 'hub_fetch_run.py', which is unanchored", findings[0])
        self.assertIn(
            "that a config in the repository root lists './hub_fetch_run.py'", findings[1]
        )
        self.assertIn("reports no Python files found", findings[1])
        self.assertIn("must sit under file_resolver.extend_exclude", findings[1])
        self.assertNotIn("force-exclude is true", findings[1])
        unforced = (
            'extend = "base.toml"\nextend-exclude = ["./hub_fetch_run.py"]\nforce-exclude = false\n'
        )
        findings = ruff({"ruff.toml": unforced})
        self.assertEqual(len(findings), 2, findings)
        self.assertIn("sets force-exclude = False", findings[0])
        self.assertIn(
            "cannot check that no inherited entry names hub_fetch_run.py unanchored.", findings[1]
        )

    def test_an_unanchored_entry_in_exclude_names_that_key(self) -> None:
        text = 'exclude = ["hub_fetch_run.py"]\nforce-exclude = true\n'
        self.assert_one(ruff({"ruff.toml": text}), "ruff.toml exclude lists", "unanchored")

    def test_the_anchored_entry_in_exclude_is_reported_as_the_wrong_key(self) -> None:
        text = 'exclude = ["./hub_fetch_run.py"]\nforce-exclude = true\n'
        self.assert_one(ruff({"ruff.toml": text}), "in exclude rather than extend-exclude")

    def test_an_absent_exclusion_is_reported_as_absent(self) -> None:
        text = '[tool.ruff]\nextend-exclude = ["build"]\nforce-exclude = true\n'
        self.assert_one(
            ruff({"pyproject.toml": text}),
            "pyproject.toml [tool.ruff] does not exclude",
            "add './hub_fetch_run.py' to extend-exclude",
        )

    def test_a_missing_or_false_force_exclude_is_reported_on_its_own(self) -> None:
        anchored = 'extend-exclude = ["./hub_fetch_run.py"]\n'
        for text, part in (
            (anchored, "does not set force-exclude"),
            (anchored + "force-exclude = false\n", "sets force-exclude = False"),
            (anchored + 'force-exclude = "true"\n', "sets force-exclude = 'true'"),
        ):
            with self.subTest(text):
                self.assert_one(ruff({"ruff.toml": text}), part, "Set force-exclude = true")

    def test_both_gaps_are_reported_distinctly(self) -> None:
        findings = ruff({"ruff.toml": 'extend-exclude = ["hub_fetch_run.py"]\n'})
        self.assertEqual(len(findings), 2, findings)
        self.assertIn("unanchored", findings[0])
        self.assertIn("does not set force-exclude", findings[1])

    def test_malformed_toml_is_reported_rather_than_raised(self) -> None:
        cases = [
            ("unparsable", {"ruff.toml": "extend-exclude = ["}, "could not be read as TOML"),
            ("tool not a table", {"pyproject.toml": "tool = 1\n"}, "holds [tool] as a value"),
            (
                "tool.ruff not a table",
                {"pyproject.toml": 'tool.ruff = "x"\n'},
                "holds [tool.ruff] as a value",
            ),
        ]
        for label, files, part in cases:
            with self.subTest(label):
                self.assert_one(ruff(files), part)

    def test_a_non_array_exclude_value_is_reported_and_not_judged_further(self) -> None:
        text = 'extend-exclude = "./hub_fetch_run.py"\nforce-exclude = true\n'
        self.assert_one(ruff({"ruff.toml": text}), "extend-exclude is not an array of strings")
        text = CONFORMANT + "exclude = [1]\n"
        self.assert_one(ruff({"ruff.toml": text}), "exclude is not an array of strings")

    def test_an_unreadable_config_is_reported_for_a_hand_check(self) -> None:
        self.assert_one(ruff({"ruff.toml": None}), "ruff: could not read ruff.toml")


class RuffExcludedCase(unittest.TestCase):
    """ruff_excluded lists the files in each folder the root config excludes, matched as ruff matches an entry."""

    PATHS = ("a.py", "src/a.py", "attic/old.py", "src/attic/old.py", "src/attic/sub/old.py")

    def excluded(self, text: str, name: str = "ruff.toml") -> list[str]:
        got, findings = audit_pyconfig.ruff_excluded(run_of({name: text}), self.PATHS)
        self.assertEqual(findings, [])
        return sorted(got)

    def test_an_entry_matches_by_name_at_any_depth_or_by_path_from_the_root(self) -> None:
        nested = ["src/attic/old.py", "src/attic/sub/old.py"]
        for entry, want in (
            ("attic", ["attic/old.py", *nested]),
            ("att*", ["attic/old.py", *nested]),
            ("**/attic", ["attic/old.py", *nested]),
            ("./attic", ["attic/old.py"]),
            ("attic/", ["attic/old.py"]),
            ("attic/*", ["attic/old.py"]),
            ("attic/**", ["attic/old.py"]),
            ("**/attic/**", ["attic/old.py", *nested]),
            ("src/attic", nested),
            ("src/attic/sub", ["src/attic/sub/old.py"]),
            ("a.py", []),
            ("*.md", []),
            ("./hub_fetch_run.py", []),
        ):
            with self.subTest(entry):
                self.assertEqual(self.excluded(f"extend-exclude = ['{entry}']"), want)

    def test_a_lint_table_entry_covers_a_folder_only_where_it_reaches_the_files(self) -> None:
        """ruff tests this list against each file alone, so a bare folder name there leaves the folder linted."""
        nested = ["src/attic/old.py", "src/attic/sub/old.py"]
        for entry, want in (
            ("attic", []),
            ("**/attic", []),
            ("attic/", []),
            ("attic/*", ["attic/old.py"]),
            ("**/attic/**", ["attic/old.py", *nested]),
            ("src/attic/*", nested),
        ):
            with self.subTest(entry):
                self.assertEqual(self.excluded(f"[lint]\nexclude = ['{entry}']"), want)
        text = "[tool.ruff.lint]\nexclude = ['attic/**']"
        self.assertEqual(self.excluded(text, "pyproject.toml"), ["attic/old.py"])
        for value in ("lint = 1", "lint.exclude = 'attic/*'", "lint.exclude = [1]"):
            with self.subTest(value):
                self.assertEqual(self.excluded(value), [])

    def test_both_keys_are_read_and_a_malformed_one_is_left_to_the_ruff_check(self) -> None:
        self.assertEqual(self.excluded("exclude = ['./attic']"), ["attic/old.py"])
        self.assertEqual(self.excluded("exclude = 'attic'\nextend-exclude = [1]"), [])

    def test_a_root_with_no_ruff_config_excludes_nothing(self) -> None:
        self.assertEqual(self.excluded("[tool.mypy]\nexclude = ['attic']", "pyproject.toml"), [])


class TypeCheckerPlatformCase(unittest.TestCase):
    def assert_one(self, findings: list[str], *parts: str) -> None:
        self.assertEqual(len(findings), 1, findings)
        for part in parts:
            self.assertIn(part, findings[0])

    def test_a_pinned_or_checker_free_config_passes(self) -> None:
        for text in (PINNED, "[tool.ruff]\n", '[tool.pyright]\npythonPlatform = "All"\n'):
            with self.subTest(text):
                self.assertEqual(platform({"pyproject.toml": text}), [])

    def test_each_unset_section_is_named_and_the_decision_handed_to_the_reader(self) -> None:
        cases = [
            (
                '[tool.mypy]\n\n[tool.pyright]\npythonPlatform = "Linux"\n',
                ["[tool.mypy] sets no platform"],
            ),
            (
                '[tool.mypy]\nplatform = "linux"\n\n[tool.pyright]\n',
                ["[tool.pyright] sets no pythonPlatform"],
            ),
            (
                "[tool.mypy]\nstrict = true\n\n[tool.pyright]\n",
                ["[tool.mypy] sets no platform and [tool.pyright] sets no pythonPlatform"],
            ),
        ]
        for text, parts in cases:
            with self.subTest(text):
                self.assert_one(
                    platform({"pyproject.toml": text}),
                    "python-platform: pyproject.toml ",
                    *parts,
                    "cannot tell whether this tree runs on one OS",
                    "(python.typecheck-platform) with `.` as a code span",
                )

    def test_each_declared_directory_is_read_and_no_other(self) -> None:
        files: dict[str, str | None] = {
            "pyproject.toml": "[tool.mypy]\n",
            "tools/a/pyproject.toml": "[tool.mypy]\n",
            "tools/b/pyproject.toml": PINNED,
            "tools/c/main.py": "",
            "tools/d/pyproject.toml": "[tool.mypy]\n",
        }
        declared = ["./tools/a/", "tools/b", "tools/c", "/abs"]
        self.assert_one(
            platform(files, pythonDirectories=declared),
            "tools/a/pyproject.toml [tool.mypy]",
            "`tools/a` as a code span",
        )

    def test_a_section_its_checker_reads_elsewhere_is_skipped(self) -> None:
        unset = "[tool.mypy]\n\n[tool.pyright]\n"
        cases = [
            ({"mypy.ini": ""}, ["[tool.pyright] sets no pythonPlatform"]),
            ({".mypy.ini": ""}, ["[tool.pyright] sets no pythonPlatform"]),
            ({"pyrightconfig.json": "{}"}, ["[tool.mypy] sets no platform"]),
            ({"mypy.ini": "", "pyrightconfig.json": "{}"}, []),
        ]
        for beside, wants in cases:
            with self.subTest(beside=sorted(beside)):
                findings = platform({"pyproject.toml": unset, **beside})
                self.assertEqual(len(findings), len(wants), findings)
                for want, finding in zip(wants, findings, strict=True):
                    self.assertIn(want, finding)
                    self.assertNotIn(" and ", finding.split(",")[0])

    def test_a_checker_file_in_another_directory_skips_nothing(self) -> None:
        files: dict[str, str | None] = {
            "mypy.ini": "",
            "tools/a/pyproject.toml": "[tool.mypy]\n",
            "pyrightconfig.json": "{}",
            "tools/a/b/.mypy.ini": "",
            "tools/b/pyproject.toml": "[tool.pyright]\n",
        }
        findings = platform(files, pythonDirectories=["tools/a", "tools/b"])
        self.assertEqual(len(findings), 2, findings)
        self.assertIn("tools/a/pyproject.toml [tool.mypy] sets no platform", findings[0])
        self.assertIn("tools/b/pyproject.toml [tool.pyright] sets no pythonPlatform", findings[1])

    def test_the_undeclared_root_is_read_only_where_it_tracks_a_pyproject(self) -> None:
        self.assertEqual(platform({"tools/pyproject.toml": "[tool.mypy]\n"}), [])
        self.assert_one(platform({"pyproject.toml": "[tool.mypy]\n"}), "pyproject.toml [tool.mypy]")

    def test_malformed_toml_is_reported_rather_than_raised(self) -> None:
        cases = [
            ("unparsable", "[tool.mypy\n", "could not be read as TOML"),
            ("tool not a table", "tool = 1\n", "holds [tool] as a value"),
            ("tool.pyright not a table", "tool.pyright = []\n", "holds [tool.pyright] as a value"),
            ("platform not a string", "[tool.mypy]\nplatform = 1\n", "platform is not a string"),
        ]
        for label, text, part in cases:
            with self.subTest(label):
                self.assert_one(platform({"pyproject.toml": text}), part)

    def test_a_malformed_section_does_not_hide_the_other_sections_gap(self) -> None:
        findings = platform({"pyproject.toml": "[tool.mypy]\nplatform = 1\n\n[tool.pyright]\n"})
        self.assertEqual(len(findings), 2, findings)
        self.assertIn("platform is not a string", findings[0])
        self.assertIn("[tool.pyright] sets no pythonPlatform", findings[1])

    def test_an_unreadable_config_is_reported_for_a_hand_check(self) -> None:
        self.assert_one(platform({"pyproject.toml": None}), "python-platform: could not read")

    def test_an_unread_tree_reports_nothing(self) -> None:
        entry = {"name": "Widget", "pythonDirectories": ["tools/a"]}
        run = audit.Run(entry, {}, "o/r", "main", {}, None, None)
        run.__dict__["entries"] = None
        self.assertEqual(check(audit_pyconfig.PLATFORM_ID, run), [])

    def test_a_driftnote_naming_the_directory_records_the_decision(self) -> None:
        files: dict[str, str | None] = {
            "pyproject.toml": "[tool.mypy]\n",
            "tools/a/pyproject.toml": "[tool.pyright]\n",
        }
        for span in ("`.`", "`/`"):
            with self.subTest(span):
                note = f"Runs on Linux and Windows (python.typecheck-platform): {span}"
                self.assertEqual(
                    platform({"pyproject.toml": "[tool.mypy]\n"}, driftNotes=[note]), []
                )
        note = "Runs on several OSes (python.typecheck-platform): `tools/a`"
        self.assert_one(
            platform(files, pythonDirectories=[".", "tools/a"], driftNotes=[note]),
            "python-platform: pyproject.toml [tool.mypy]",
        )

    def test_an_exemption_the_check_no_longer_needs_is_stale(self) -> None:
        files: dict[str, str | None] = {
            "pyproject.toml": PINNED,
            "tools/a/pyproject.toml": "[tool.mypy]\n",
        }
        note = "Cross-platform (python.typecheck-platform): `.` `tools/a` `tools/gone`"
        self.assert_one(
            platform(files, pythonDirectories=[".", "tools/a"], driftNotes=[note]),
            "exempts 2 directory(ies) this check does not report",
            ": ., tools/gone",
        )

    def test_each_driftnote_with_a_stale_exemption_gets_its_own_finding(self) -> None:
        files: dict[str, str | None] = {"pyproject.toml": PINNED}
        notes = [
            "Cross-platform (python.typecheck-platform): `tools/x`",
            "Also cross-platform (python.typecheck-platform): `tools/y`",
        ]
        got = platform(files, driftNotes=notes)
        self.assertEqual(len(got), 2, got)
        self.assertIn(": tools/x", got[0])
        self.assertIn(": tools/y", got[1])

    def test_an_exemption_on_an_unread_config_is_not_called_stale(self) -> None:
        note = "Cross-platform (python.typecheck-platform): `.`"
        self.assert_one(
            platform({"pyproject.toml": "[tool.mypy\n"}, driftNotes=[note]),
            "could not be read as TOML",
        )

    def test_a_driftnote_naming_no_directory_is_reported(self) -> None:
        note = "Runs everywhere (python.typecheck-platform)."
        findings = platform({"pyproject.toml": PINNED}, driftNotes=[note])
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("names no directory as a code span", findings[0])

    def test_the_driftnote_is_a_suppression_the_freshness_check_leaves_alone(self) -> None:
        self.assertTrue(audit.is_suppression_id({"types": ["python"]}, audit_pyconfig.PLATFORM_ID))


if __name__ == "__main__":
    unittest.main()
